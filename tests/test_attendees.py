"""A06 HTTP and PostgreSQL acceptance tests."""

import asyncio
import csv
import json
import os
import struct
import zlib
from datetime import UTC, datetime
from io import BytesIO, StringIO

import httpx
import pytest
from PIL import Image

from gatehouse.api import admission
from gatehouse.attendees import routes as attendee_routes
from gatehouse.attendees.service import CSV_BYTES
from gatehouse.db.transactions import transaction
from gatehouse.events.covers import COVER_BYTES
from gatehouse.ids import new_id
from test_events import publish
from test_finance import bought, finance_reconcile, join, ledger, org_overlap, refund, topics
from test_identity import ORG_LOCK_QUERY, add_member, assert_error, create_org, headers, org_guard, register
from test_orders import (
    cancel, counts, create, created, event_overlap, fixture_event, line, pause_worker, query, reconcile,
    set_overdue, shop, status_counts, tcp,  # noqa: F401
)

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.database,
    pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service."),
]


def csv_file(*rows):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("email", "name", "ticket_type"))
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def people(count, *, name="Test Guest", ticket_type="General"):
    return [(f"guest{index}@example.test", name, ticket_type) for index in range(count)]


async def upload_csv(client, path, actor, file):
    return await client.post(path + "/attendees/import", headers=headers(actor),
                             files={"file": ("guests.csv", file, "text/csv")})


async def scan(client, path, actor, code):
    return await client.post(path + "/check-in", headers=headers(actor), json={"code": code})


async def attendees(client, path, actor, **params):
    response = await client.get(path + "/attendees", headers=headers(actor), params=params)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"items", "next_cursor"}
    return response.json()


def image_bytes(fmt, color="red"):
    file = BytesIO()
    Image.new("RGB", (16, 9), color=color).save(file, format=fmt)
    return file.getvalue()


def png_chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


async def upload_cover(client, path, actor, file):
    return await client.put(path + "/cover", headers=headers(actor),
                            files={"file": ("../../untrusted.svg", file, "text/html")})


async def check_messages(pool, event):
    return await query(pool, """
        SELECT payload FROM outbox WHERE topic = 'ticket.checked_in' AND payload->>'event_id' = %s
        ORDER BY created_at, id
    """, (event["id"],))


async def test_check_in_authorization_timestamp_and_ticket_states(shop):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 840})
    wrong_path, _, _ = await fixture_event(shop, {})
    buyer, staff = await register(client), await register(client)
    other_org = await create_org(client, buyer)
    await add_member(client, org, owner, staff)
    purchase = await bought(client, event, buyer, ticket_type, 3)
    one, two, three = purchase["tickets"]
    assert_error(await client.post(path + "/check-in", content=b"bad"), 401, "unauthenticated")
    assert_error(await scan(client, path, buyer, one["code"]), 404, "not_found")
    foreign_path = f"/api/orgs/{other_org['id']}/events/{event['id']}"
    assert_error(await scan(client, foreign_path, buyer, one["code"]), 404, "not_found")
    assert_error(await scan(client, wrong_path, owner, one["code"]), 404, "not_found")
    assert_error(await scan(client, path, staff, new_id()), 404, "not_found")
    assert_error(await scan(client, path, owner, ""), 400, "validation_error")
    before = datetime.now(UTC)
    for actor, ticket in ((owner, one), (staff, two)):
        response = await scan(client, path, actor, ticket["code"])
        assert response.status_code == 200, response.text
        checked = response.json()["ticket"]
        assert checked == {**ticket, "status": "checked_in", "checked_in_at": checked["checked_in_at"]}
        assert checked["checked_in_at"].endswith("Z")
        assert before <= datetime.fromisoformat(checked["checked_in_at"]) <= datetime.now(UTC)
    assert_error(await scan(client, path, owner, one["code"]), 409, "already_checked_in")
    assert (await refund(client, org, purchase["order"], owner, [three["id"]])).status_code == 201
    assert_error(await scan(client, path, staff, three["code"]), 409, "ticket_void")
    messages = await check_messages(pool, event)
    assert [payload["ticket_id"] for (payload,) in messages] == [one["id"], two["id"]]
    for (payload,), ticket in zip(messages, (one, two), strict=True):
        assert set(payload) == {"event_id", "ticket_id", "checked_in_at"}
        assert ticket["code"] not in json.dumps(payload)
    assert await counts(pool, event) == {ticket_type: (0, 2, 10)}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_attendee_search_pagination_and_isolation(shop):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 55, "quantity": 140})
    alternate_path, _, _ = await fixture_event(shop, {})
    buyer_email = f"{new_id().lower().replace('_', 'x')}@example.test"
    buyer, staff = await register(client, address=buyer_email), await register(client)
    outsider_org = await create_org(client, buyer)
    other_path, _, _ = await fixture_event((client, pool, buyer, outsider_org), {})
    await add_member(client, org, owner, staff)
    purchase = await bought(client, event, buyer, ticket_type, 3)
    valid, void, checked = purchase["tickets"]
    assert (await scan(client, path, staff, checked["code"])).is_success
    assert (await refund(client, org, purchase["order"], owner, [void["id"]])).is_success
    special = ("First_%@example.test", 'Élodie, "A"\nSecond', "General")
    file = csv_file(special, *people(103, name="Common Guest"))
    assert (await upload_csv(client, path, staff, file)).json() == {"imported": 104, "errors": []}
    assert (await upload_csv(client, alternate_path, owner, csv_file(special))).is_success
    first = await attendees(client, path, owner)
    assert len(first["items"]) == 50
    assert [(row["id"], row["status"]) for row in first["items"][:3]] == [
        (valid["id"], "valid"), (void["id"], "void"), (checked["id"], "checked_in"),
    ]
    imported = first["items"][3]
    assert (imported["order"], imported["unit_price_cents"], imported["holder_email"], imported["holder_name"]) == (
        None, 0, special[0].lower(), special[1],
    )
    assert len((await attendees(client, path, owner, limit=50_000))["items"]) == 100
    second = await attendees(client, path, owner, cursor=first["next_cursor"], limit=100)
    combined = first["items"] + second["items"]
    assert second["next_cursor"] is None and len({row["id"] for row in combined}) == 107
    assert [(row["created_at"], row["id"]) for row in combined] == sorted(
        (row["created_at"], row["id"]) for row in combined
    )
    for search in ("ÉLODIE", "first_%", "%", "_", '"A"\nSeC'):
        assert (await attendees(client, path, staff, q=search))["items"] == [imported]
    assert (await attendees(client, path, staff, q=buyer["user"]["email"].upper()))["items"] == first["items"][:3]
    assert (await attendees(client, path, staff, q="%_"))["items"] == []
    filtered = await attendees(client, path, owner, q="guest", limit=1)
    assert len((await attendees(client, path, owner, q="guest", cursor=filtered["next_cursor"]))["items"]) == 50
    for target, actor, parameters in (
        (alternate_path, owner, {"cursor": first["next_cursor"]}),
        (other_path, buyer, {"cursor": first["next_cursor"]}),
        (path, staff, {"cursor": first["next_cursor"]}),
        (path, owner, {"q": "other", "cursor": filtered["next_cursor"]}),
        (path, owner, {"limit": 0}), (path, owner, {"cursor": "forged"}),
        (path, owner, {"q": "\x00"}),
    ):
        assert_error(await client.get(target + "/attendees", headers=headers(actor), params=parameters),
                     400, "validation_error")
    assert_error(await client.get(f"/api/orgs/{org['id']}/orders", headers=headers(owner),
                                  params={"cursor": first["next_cursor"]}), 400, "validation_error")
    assert_error(await client.get(path + "/attendees", headers=headers(buyer), params={"limit": 0}), 404, "not_found")
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_csv_import_row_validation_and_comp_accounting(shop):
    client, pool, owner, org = shop
    path, event, (general, duplicate_a, duplicate_b) = await fixture_event(
        shop, {"quantity": 20, "price_cents": 300}, {"name": "Duplicate"}, {"name": "Duplicate"}, published=False,
    )
    file = b"\xef\xbb\xbf" + csv_file(
        ("GUEST@example.test", 'Zoé, "First"\nSecond', "General"),
        ("bad", "No valid email", "General"),
        ("a@example.test", "No valid type", "Wrong"),
        (),
        ("a@example.test", " ", "General"),
        ("a@example.test", "Wrong number of columns"),
        ("a@example.test", "Ambiguous", "Duplicate"),
        ("GUEST@example.test", "Repeat attendee", "General"),
        ("a@example.test", "Missing type", ""),
    )
    response = await upload_csv(client, path, owner, file)
    assert response.status_code == 200, response.text
    assert response.json()["imported"] == 2
    errors = response.json()["errors"]
    assert [error["row"] for error in errors] == [2, 3, 4, 5, 6, 7, 9]
    assert all(set(error) == {"row", "reason"} and error["reason"] for error in errors)
    assert "Unknown ticket type" in errors[1]["reason"] and "Multiple ticket types" in errors[5]["reason"]
    items = (await attendees(client, path, owner))["items"]
    assert [row["holder_name"] for row in items] == ['Zoé, "First"\nSecond', "Repeat attendee"]
    assert all(item["order"] is None and item["unit_price_cents"] == 0 for item in items)
    assert len({row["code"] for row in items}) == 2
    assert await counts(pool, event) == {general: (0, 2, 20), duplicate_a: (0, 0, 10), duplicate_b: (0, 0, 10)}
    assert await query(pool, "SELECT count(*) FROM orders WHERE event_id = %s", (event["id"],)) == [(0,)]
    assert (await ledger(client, org, owner)).json()["items"] == []
    assert await topics(pool, org) == {}
    await reconcile(pool, event)
    assert (await client.post(path + "/cancel", headers=headers(owner))).is_success
    assert_error(await upload_csv(client, path, owner, csv_file(*people(1))), 409, "event_cancelled")
    assert_error(await upload_csv(client, path, owner, b"invalid header\n"), 400, "validation_error")
    assert all(row["status"] == "void" for row in (await attendees(client, path, owner))["items"])
    assert await query(pool, "SELECT count(*) FROM refunds WHERE event_id = %s", (event["id"],)) == [(0,)]
    assert (await ledger(client, org, owner)).json()["items"] == []
    assert await topics(pool, org) == {"event.cancelled": 1}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_csv_import_limits_and_atomic_sold_out(shop):
    client, pool, owner, org = shop
    path, event, (general, small) = await fixture_event(
        shop, {"quantity": 1002}, {"name": "Limited", "quantity": 1},
    )
    too_many = await upload_csv(client, path, owner, csv_file(*people(1001)))
    assert_error(too_many, 413, "payload_too_large")
    for file in (b"email,name,ticket_type\n\xff", b"email,name,ticket_type\ne@example.test,\"unfinished",
                 b"name,email,ticket_type\n", b'email,name,ticket_type\n"a"junk,b,c\n'):
        assert_error(await upload_csv(client, path, owner, file), 400, "validation_error")
    mixed = csv_file(*people(1), *people(2, ticket_type="Limited"))
    assert_error(await upload_csv(client, path, owner, mixed), 409, "sold_out")
    assert (await attendees(client, path, owner))["items"] == []
    assert await counts(pool, event) == {general: (0, 0, 1002), small: (0, 0, 1)}
    large = b"email,name,ticket_type\nx@example.test," + b"A" * (CSV_BYTES - 46) + b",General"
    assert len(large) == CSV_BYTES
    assert_error(await upload_csv(client, path, owner, large + b"\n"), 413, "payload_too_large")
    assert (await upload_csv(client, path, owner, large)).json() == {"imported": 1, "errors": []}
    assert (await upload_csv(client, path, owner, csv_file(*people(1000)))).json() == {"imported": 1000, "errors": []}
    assert await query(pool, """
        SELECT count(*), count(DISTINCT code), count(order_id), sum(unit_price_cents)
        FROM tickets WHERE event_id = %s
    """, (event["id"],)) == [(1001, 1001, 0, 0)]
    assert await counts(pool, event) == {general: (0, 1001, 1002), small: (0, 0, 1)}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_csv_export_all_statuses_quoting_and_formula_escaping(shop):
    client, pool, owner, org = shop
    path, event, (general, _) = await fixture_event(
        shop, {"quantity": 140}, {"name": "@danger, Inc.", "quantity": 10},
    )
    foreign, _, _ = await fixture_event(shop, {})
    buyer, staff = await register(client), await register(client)
    await add_member(client, org, owner, staff)
    purchase = await bought(client, event, buyer, general, 3)
    checked, void, _ = purchase["tickets"]
    stamped = (await scan(client, path, staff, checked["code"])).json()["ticket"]
    assert (await refund(client, org, purchase["order"], owner, [void["id"]])).is_success
    dangerous = ["=1+1", " +1", "\t-1", "\r\n@demo", "\u200b\x1f =2", "＝2", "\tordinary"]
    special_name = 'Zoé, "Quoted"\nTwo'
    special = [("+tag@example.test", special_name, "@danger, Inc.")] + [
        (f"formula{index}@example.test", value, "General") for index, value in enumerate(dangerous)
    ]
    assert (await upload_csv(client, path, owner, csv_file(*people(101), *special))).json()["imported"] == 109
    assert (await upload_csv(client, foreign, owner, csv_file(("other@example.test", "Other Event", "General")))).is_success
    response = await client.get(path + "/attendees.csv", headers=headers(staff))
    assert response.status_code == 200 and response.headers["content-type"] == "text/csv; charset=utf-8"
    assert response.headers["x-content-type-options"] == "nosniff"
    exported = list(csv.reader(StringIO(response.text, newline=""), strict=True))
    assert exported[0] == ["ticket_id", "email", "name", "ticket_type", "seat", "status", "checked_in_at"]
    assert len(exported) == 113
    first, second, third = exported[1:4]
    assert first == [checked["id"], checked["holder_email"], checked["holder_name"], "General", "", "checked_in", stamped["checked_in_at"]]
    assert second[0] == void["id"] and second[-2:] == ["void", ""] and third[-2:] == ["valid", ""]
    assert exported[-8][1:] == ["'+tag@example.test", special_name, "'@danger, Inc.", "", "valid", ""]
    assert [row[2] for row in exported[-7:]] == ["'" + value for value in dangerous]
    assert await query(pool, """
        SELECT holder_name FROM tickets WHERE event_id = %s AND holder_email LIKE 'formula%%' ORDER BY holder_email
    """, (event["id"],)) == [(value,) for value in dangerous]
    assert not any("other@example.test" in row for row in exported)
    empty_path, _, _ = await fixture_event(shop, {})
    empty = await client.get(empty_path + "/attendees.csv", headers=headers(owner))
    assert empty.status_code == 200 and empty.content == b"ticket_id,email,name,ticket_type,seat,status,checked_in_at\r\n"
    assert_error(await client.get(path + "/attendees.csv", headers=headers(buyer)), 404, "not_found")
    await reconcile(pool, event)


async def test_csv_export_uses_the_authorization_snapshot(shop, monkeypatch):
    client, _, owner, _ = shop
    path, _, _ = await fixture_event(shop, {})
    authorized = asyncio.Event()
    resume = asyncio.Event()
    original = attendee_routes.require_event_access
    checks = 0

    async def pause_export(connection, org_id, actor_id, action, **kwargs):
        nonlocal checks
        result = await original(connection, org_id, actor_id, action, **kwargs)
        if action == attendee_routes.OrgAction.EXPORT_CSV:
            checks += 1
            # Check 1 refuses outsiders before queueing; check 2 opens the streaming snapshot.
            if checks == 2:
                authorized.set()
                await resume.wait()
        return result

    monkeypatch.setattr(attendee_routes, "require_event_access", pause_export)
    async with asyncio.timeout(5), asyncio.TaskGroup() as requests:
        export = requests.create_task(client.get(path + "/attendees.csv", headers=headers(owner)))
        await authorized.wait()
        try:
            imported = await upload_csv(client, path, owner, csv_file(("later@example.test", "Later", "General")))
            assert imported.json()["imported"] == 1
        finally:
            resume.set()
    first = export.result()
    assert first.status_code == 200
    assert len(list(csv.reader(StringIO(first.text)))) == 1
    current = await client.get(path + "/attendees.csv", headers=headers(owner))
    assert "later@example.test" in current.text


async def test_csv_export_queue_follows_authorization_and_releases_slots(shop, monkeypatch):
    # Internal resource bound (not a published rule): two exports stream per API process and
    # further authorized exports wait for a slot (A12.1) instead of failing at once.
    client, _, owner, _ = shop
    path, _, _ = await fixture_event(shop, {})
    outsider = await register(client)
    url = path + "/attendees.csv"
    header = "ticket_id,email,name,ticket_type,seat,status,checked_in_at\r\n"
    started, both_streaming, resume, limiters = [], asyncio.Event(), asyncio.Event(), []
    original_export, original_admitted = attendee_routes.service.export_csv, attendee_routes.admitted

    def recording_admitted(limiter, **kwargs):
        limiters.append(limiter)
        return original_admitted(limiter, **kwargs)

    async def held_export(connection, event_id):
        started.append(event_id)
        if len(started) == 2:
            both_streaming.set()
        await resume.wait()
        async for chunk in original_export(connection, event_id):
            yield chunk

    async def queued(count):
        async with asyncio.timeout(5):
            while limiters[0].statistics().tasks_waiting < count:
                await asyncio.sleep(0.01)

    monkeypatch.setattr(attendee_routes, "admitted", recording_admitted)
    monkeypatch.setattr(attendee_routes.service, "export_csv", held_export)
    async with asyncio.timeout(15), asyncio.TaskGroup() as requests:
        streams = [requests.create_task(client.get(url, headers=headers(owner))) for _ in range(2)]
        await both_streaming.wait()
        try:
            # Callers without access are refused immediately, never queued.
            assert_error(await client.get(url), 401, "unauthenticated")
            assert_error(await client.get(url, headers=headers(outsider)), 404, "not_found")
            waiting = [requests.create_task(client.get(url, headers=headers(owner))) for _ in range(3)]
            await queued(3)
            assert len(started) == 2 and not any(task.done() for task in waiting)
        finally:
            resume.set()
    limiter = limiters[0]
    results = [task.result() for task in streams + waiting]
    assert [(response.status_code, response.text) for response in results] == [(200, header)] * 5
    assert len(started) == 5
    assert limiter.available_tokens == 2 and limiter.statistics().tasks_waiting == 0

    # A queued export gives up after the bounded wait and releases its place in the queue.
    resume.clear()
    started.clear()
    both_streaming.clear()
    monkeypatch.setattr(admission, "WAIT_SECONDS", 0.3)
    async with asyncio.timeout(15), asyncio.TaskGroup() as requests:
        streams = [requests.create_task(client.get(url, headers=headers(owner))) for _ in range(2)]
        await both_streaming.wait()
        try:
            assert_error(await client.get(url, headers=headers(owner)), 503, "service_unavailable")
            assert limiter.statistics().tasks_waiting == 0
        finally:
            resume.set()
    assert [(stream.result().status_code, stream.result().text) for stream in streams] == [(200, header)] * 2
    assert limiter.available_tokens == 2

    # An export that fails while streaming also returns its slot.
    async def failing_export(connection, event_id):
        raise RuntimeError("synthetic export failure")
        yield  # pragma: no cover

    monkeypatch.setattr(attendee_routes.service, "export_csv", failing_export)
    for _ in range(3):
        with pytest.raises(httpx.HTTPError):
            await client.get(url, headers=headers(owner))
    assert limiter.available_tokens == 2 and limiter.statistics().tasks_waiting == 0
    monkeypatch.setattr(attendee_routes.service, "export_csv", original_export)
    again = await asyncio.gather(*(client.get(url, headers=headers(owner)) for _ in range(4)))
    assert [(response.status_code, response.text) for response in again] == [(200, header)] * 4


async def test_cover_bytes_validation_replacement_and_visibility(shop):
    client, pool, owner, org = shop
    path, event, _ = await fixture_event(shop, {}, published=False)
    staff = await register(client)
    await add_member(client, org, owner, staff)
    png = image_bytes("PNG")
    jpeg = image_bytes("JPEG", "blue")
    url = f"/api/events/{event['id']}/cover"
    assert event["cover_url"] is None
    assert_error(await client.get(url), 404, "not_found")
    upload = await upload_cover(client, path, staff, png)
    assert upload.status_code == 200 and upload.json() == {"cover_url": url}
    assert_error(await client.get(url), 404, "not_found")
    assert (await publish(client, path, owner))["cover_url"] == url
    for file, media in ((png, "image/png"), (jpeg, "image/jpeg")):
        assert (await upload_cover(client, path, owner, file)).is_success
        response = await client.get(url)
        assert response.status_code == 200 and response.content == file
        assert response.headers["content-type"] == media
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "no-store"
    for file in (image_bytes("GIF"), png[:-12], jpeg[:-2], b"\x89PNG\r\n\x1a\nnot an image", b"no image"):
        assert_error(await upload_cover(client, path, staff, file), 400, "unsupported_media_type")
        assert (await client.get(url)).content == jpeg
    header = struct.pack(">IIBBBBB", 6_000, 6_000, 8, 2, 0, 0, 0)
    large_dimensions = png[:8] + png_chunk(b"IHDR", header) + png[33:]
    assert_error(await upload_cover(client, path, owner, large_dimensions), 400, "validation_error")
    exact = png[:-12] + png_chunk(b"vpAg", b"a" * (COVER_BYTES - len(png) - 12)) + png[-12:]
    assert len(exact) == COVER_BYTES
    assert_error(await upload_cover(client, path, owner, exact + b"a"), 413, "payload_too_large")
    assert (await upload_cover(client, path, owner, exact)).is_success
    assert (await client.get(url)).content == exact
    assert (await client.get(f"/api/events/{event['id']}")).json()["event"]["cover_url"] == url
    assert (await client.post(path + "/cancel", headers=headers(owner))).is_success
    assert_error(await client.get(url), 404, "not_found")
    _, no_cover, _ = await fixture_event(shop, {})
    assert_error(await client.get(f"/api/events/{no_cover['id']}/cover"), 404, "not_found")
    assert_error(await client.get(f"/api/events/{new_id()}/cover"), 404, "not_found")
    assert await query(pool, "SELECT count(*) FROM event_covers WHERE event_id = %s", (event["id"],)) == [(1,)]


async def test_malformed_multipart_precedence_and_chunked_byte_limits(shop):
    client, _, owner, org = shop
    path, event, _ = await fixture_event(shop, {})
    outsider = await register(client)
    other_org = await create_org(client, outsider)
    other_path = f"/api/orgs/{other_org['id']}/events/{event['id']}"
    mime = {"Content-Type": "multipart/form-data; boundary=gh-test-boundary"}
    truncated = b'--gh-test-boundary\r\nContent-Disposition: form-data; name="file"\r\n\r\nunfinished'
    for method, suffix in (("POST", "/attendees/import"), ("PUT", "/cover")):
        assert_error(await client.request(method, path + suffix, content=truncated, headers=mime), 401, "unauthenticated")
        assert_error(await client.request(method, path + suffix, content=truncated, headers=mime | headers(outsider)),
                     404, "not_found")
        assert_error(await client.request(method, other_path + suffix, content=truncated, headers=mime | headers(outsider)),
                     404, "not_found")
        assert_error(await client.request(method, path + suffix, content=truncated, headers=mime | headers(owner)),
                     400, "validation_error")
        assert_error(await client.request(method, path + suffix, files={"other": ("a", b"data")}, headers=headers(owner)),
                     400, "validation_error")
        assert_error(await client.request(method, path + suffix, headers=headers(owner),
                                          files=[("file", ("a", b"x")), ("file", ("b", b"y"))]), 400, "validation_error")
        assert_error(await client.request(method, path + suffix, content=b"bad", headers=headers(owner)),
                     400, "validation_error")

    async def chunked(size):
        yield b'--gh-test-boundary\r\nContent-Disposition: form-data; name="file"\r\n\r\n'
        for offset in range(0, size, 32_768):
            yield b"a" * min(32_768, size - offset)
        yield b"\r\n--gh-test-boundary--\r\n"

    for method, suffix, maximum in (("POST", "/attendees/import", CSV_BYTES), ("PUT", "/cover", COVER_BYTES)):
        response = await client.request(method, path + suffix, headers=mime | headers(owner), content=chunked(maximum + 1))
        assert_error(response, 413, "payload_too_large")
    assert (await attendees(client, path, owner))["items"] == []


async def test_ordinary_zero_refund_replay_and_unmoved_summary(shop):
    client, pool, owner, org = shop
    path, event, (free, paid) = await fixture_event(shop, {}, {"name": "Paid", "price_cents": 400})
    buyer = await register(client)
    await bought(client, event, buyer, paid)
    purchase = await bought(client, event, buyer, free)
    ticket_id = purchase["tickets"][0]["id"]
    args = (client, org, purchase["order"], owner, [ticket_id])
    initial = (await ledger(client, org, owner)).json()["summary"]
    issued = await refund(*args, key="a06-free-refund")
    assert issued.status_code == 201 and issued.json()["refund"]["amount_cents"] == 0
    assert (await refund(*args, key="a06-free-refund")).content == issued.content
    assert_error(await refund(*args, key="a06-another-key"), 409, "invalid_order_state")
    assert await query(pool, """
        SELECT type, amount_cents, refund_id FROM ledger_entries WHERE order_id = %s
    """, (purchase["order"]["id"],)) == [("refund", 0, issued.json()["refund"]["id"])]
    assert (await ledger(client, org, owner)).json()["summary"] == initial
    assert (await topics(pool, org))["order.refunded"] == 1
    assert (await client.post(path + "/cancel", headers=headers(owner))).is_success
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_waitlist_releases_after_start_without_new_joins_or_purchases(pause_worker, shop):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 113, "quantity": 3})
    buyer, one, two, three, late = [await register(client) for _ in range(5)]
    purchased = await bought(client, event, buyer, ticket_type)
    pending = [created(await create(client, event, buyer, line(ticket_type)))["order"] for _ in range(2)]
    for number, waiter in enumerate((one, two, three), 1):
        joined = await join(client, event, ticket_type, waiter)
        assert joined.status_code == 201 and joined.json()["position"] == number
    await query(pool, "UPDATE events SET starts_at = clock_timestamp() WHERE id = %s", (event["id"],))
    assert_error(await join(client, event, ticket_type, late), 409, "sales_closed")
    assert_error(await create(client, event, late, line(ticket_type)), 409, "sales_closed")
    assert (await refund(client, org, purchased["order"], owner, [purchased["tickets"][0]["id"]])).is_success
    assert (await cancel(client, pending[0], buyer)).is_success
    await set_overdue(pool, pending[1])
    assert (await client.get(f"/api/events/{event['id']}")).is_success
    assert await query(pool, """
        SELECT user_id, status FROM orders WHERE event_id = %s AND source = 'waitlist' ORDER BY created_at, id
    """, (event["id"],)) == [(waiter["user"]["id"], "pending") for waiter in (one, two, three)]
    assert (await topics(pool, org))["waitlist.promoted"] == 3
    await reconcile(pool, event)
    await finance_reconcile(pool, org)
    assert (await client.post(path + "/cancel", headers=headers(owner))).is_success
    assert (await topics(pool, org))["waitlist.promoted"] == 3


async def test_fifty_simultaneous_check_ins(shop):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {})
    ticket = (await bought(client, event, owner, ticket_type))["tickets"][0]
    requests = [scan(client, path, owner, ticket["code"]) for _ in range(50)]
    responses = await org_overlap(pool, org, requests, minimum=7)
    assert status_counts(responses) == {(200, None): 1, (409, "already_checked_in"): 49}
    winner = next(response.json()["ticket"] for response in responses if response.is_success)
    assert (await attendees(client, path, owner))["items"] == [winner]
    ((payload,),) = await check_messages(pool, event)
    assert payload == {"ticket_id": ticket["id"], "event_id": event["id"], "checked_in_at": winner["checked_in_at"]}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def ordered_org_race(pool, org, first, second):
    """Release the real organization lock only once both HTTP requests are waiting."""
    async with asyncio.timeout(15), asyncio.TaskGroup() as group:
        async with transaction(pool) as connection:
            await org_guard(org)(connection)
            pending = []
            for position, call in enumerate((first, second), 1):
                pending.append(group.create_task(call()))
                while True:
                    ((waiters,),) = await query(pool, """
                        SELECT count(*) FROM pg_stat_activity
                        WHERE application_name = 'gatehouse' AND wait_event_type = 'Lock' AND query LIKE %s
                    """, (ORG_LOCK_QUERY,))
                    if waiters >= position:
                        break
                    await asyncio.sleep(0.01)
        assert len(pending) == 2
    return [task.result() for task in pending]


@pytest.mark.parametrize("scan_first", [True, False], ids=["scan-first", "refund-first"])
async def test_check_in_races_refund(shop, scan_first):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 500})
    purchase = await bought(client, event, owner, ticket_type)
    ticket = purchase["tickets"][0]

    async def scan_request():
        return await scan(client, path, owner, ticket["code"])

    async def refund_request():
        return await refund(client, org, purchase["order"], owner, [ticket["id"]])

    actions = (scan_request, refund_request) if scan_first else (refund_request, scan_request)
    winner, loser = await ordered_org_race(pool, org, *actions)
    assert winner.status_code == (200 if scan_first else 201)
    assert_error(loser, 409, "ticket_checked_in" if scan_first else "ticket_void")
    assert len(await check_messages(pool, event)) == int(scan_first)
    assert (await attendees(client, path, owner))["items"][0]["status"] == ("checked_in" if scan_first else "void")
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


@pytest.mark.parametrize("scan_first", [True, False], ids=["scan-first", "cancel-first"])
async def test_check_in_races_event_cancellation(shop, scan_first):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 500})
    purchase = await bought(client, event, owner, ticket_type)
    ticket = purchase["tickets"][0]

    async def scan_request():
        return await scan(client, path, owner, ticket["code"])

    async def cancel_request():
        return await client.post(path + "/cancel", headers=headers(owner))

    actions = (scan_request, cancel_request) if scan_first else (cancel_request, scan_request)
    responses = await ordered_org_race(pool, org, *actions)
    if scan_first:
        assert [response.status_code for response in responses] == [200, 200]
    else:
        assert responses[0].status_code == 200
        assert_error(responses[1], 409, "ticket_void")
    rows = (await attendees(client, path, owner))["items"]
    assert len(rows) == 1 and rows[0]["status"] == "void"
    assert (rows[0]["checked_in_at"] is not None) == scan_first
    assert len(await check_messages(pool, event)) == int(scan_first)
    assert (await ledger(client, org, owner)).json()["summary"] == {
        "gross_cents": 500, "refunded_cents": 500, "net_cents": 0, "fees_cents": 0, "tax_cents": 0
    }
    assert (await topics(pool, org))["event.cancelled"] == 1
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_concurrent_imports_are_atomic_on_sold_out(shop):
    client, pool, owner, org = shop
    path, event, (first, second) = await fixture_event(shop, {"quantity": 20}, {"name": "Limited", "quantity": 5})
    file = csv_file(*people(4), *people(4, ticket_type="Limited"))
    responses = await org_overlap(pool, org, [upload_csv(client, path, owner, file) for _ in range(8)], minimum=5)
    assert status_counts(responses) == {(200, None): 1, (409, "sold_out"): 7}
    assert next(r.json() for r in responses if r.is_success) == {"imported": 8, "errors": []}
    assert await counts(pool, event) == {first: (0, 4, 20), second: (0, 4, 5)}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_import_and_public_order_share_inventory(shop):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 700, "quantity": 4})
    calls = [upload_csv(client, path, owner, csv_file(*people(3))), create(client, event, owner, line(ticket_type, 3))]
    imported, ordered = await event_overlap(pool, event, calls)
    assert (imported.status_code, ordered.status_code) in {(200, 409), (409, 201)}
    rejected = ordered if imported.is_success else imported
    assert_error(rejected, 409, "sold_out")
    assert await counts(pool, event) == {ticket_type: (0, 3, 4) if imported.is_success else (3, 0, 4)}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_import_competes_with_expiry_and_fifo_promotion(pause_worker, shop):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 700, "quantity": 1})
    held = created(await create(client, event, owner, line(ticket_type)))["order"]
    waiters = [await register(client), await register(client)]
    for expected, waiter in enumerate(waiters, 1):
        assert (await join(client, event, ticket_type, waiter)).json() == {"position": expected}
    await set_overdue(pool, held)
    imported, repaired = await event_overlap(pool, event, [
        upload_csv(client, path, owner, csv_file(*people(1))),
        client.get(f"/api/events/{event['id']}"),
    ])
    assert_error(imported, 409, "sold_out")
    assert repaired.status_code == 200
    assert await counts(pool, event) == {ticket_type: (1, 0, 1)}
    assert await query(pool, "SELECT status FROM orders WHERE id = %s", (held["id"],)) == [("expired",)]
    assert await query(pool, """
        SELECT user_id, status FROM orders WHERE event_id = %s AND source = 'waitlist'
    """, (event["id"],)) == [(waiters[0]["user"]["id"], "pending")]
    assert await query(pool, "SELECT user_id FROM waitlist_entries WHERE event_id = %s", (event["id"],)) == [
        (waiters[1]["user"]["id"],),
    ]
    assert (await attendees(client, path, owner))["items"] == []
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_import_honors_a05_remaining_queue_with_released_units(shop):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 400, "quantity": 1})
    held = created(await create(client, event, owner, line(ticket_type)))["order"]
    waiting = await register(client)
    assert (await join(client, event, ticket_type, waiting)).json() == {"position": 1}
    # Reconstruct the persisted A05 outcome of a post-start cancellation without promotion.
    async with transaction(pool) as connection:
        await connection.execute("UPDATE events SET starts_at = clock_timestamp() WHERE id = %s", (event["id"],))
        await connection.execute("UPDATE ticket_types SET held = 0 WHERE id = %s", (ticket_type,))
        await connection.execute("UPDATE orders SET status = 'cancelled' WHERE id = %s", (held["id"],))
    await reconcile(pool, event)
    assert_error(await upload_csv(client, path, owner, csv_file(*people(1))), 409, "sold_out")
    assert await query(pool, """
        SELECT user_id, status FROM orders WHERE source = 'waitlist' AND event_id = %s
    """, (event["id"],)) == [(waiting["user"]["id"], "pending")]
    assert (await attendees(client, path, owner))["items"] == []
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


@pytest.mark.parametrize("import_first", [True, False], ids=["import-first", "cancel-first"])
async def test_import_races_cancellation(shop, import_first):
    client, pool, owner, org = shop
    path, event, (ticket_type,) = await fixture_event(shop, {"price_cents": 100})

    async def import_request():
        return await upload_csv(client, path, owner, csv_file(*people(3)))

    async def cancel_request():
        return await client.post(path + "/cancel", headers=headers(owner))

    actions = (import_request, cancel_request) if import_first else (cancel_request, import_request)
    responses = await ordered_org_race(pool, org, *actions)
    if import_first:
        assert [response.status_code for response in responses] == [200, 200]
    else:
        assert responses[0].status_code == 200
        assert_error(responses[1], 409, "event_cancelled")
    rows = (await attendees(client, path, owner))["items"]
    assert len(rows) == (3 if import_first else 0)
    assert all(row["status"] == "void" and row["order"] is None for row in rows)
    assert await counts(pool, event) == {ticket_type: (0, 0, 10)}
    assert (await ledger(client, org, owner)).json()["items"] == []
    assert await topics(pool, org) == {"event.cancelled": 1}
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def test_concurrent_cover_replacements_are_atomic(shop):
    client, pool, owner, org = shop
    path, event, _ = await fixture_event(shop, {})
    covers = {"image/png": image_bytes("PNG", "red"), "image/jpeg": image_bytes("JPEG", "blue")}
    url = f"/api/events/{event['id']}/cover"
    assert (await upload_cover(client, path, owner, covers["image/png"])).is_success
    uploads = [upload_cover(client, path, owner, content) for _ in range(5) for content in covers.values()]
    responses = await org_overlap(pool, org, uploads, minimum=4)
    assert all(response.status_code == 200 and response.json() == {"cover_url": url} for response in responses)
    response = await client.get(url)
    assert response.status_code == 200 and response.content == covers[response.headers["content-type"]]
    assert await query(pool, """
        SELECT media_type, content FROM event_covers WHERE event_id = %s
    """, (event["id"],)) == [(response.headers["content-type"], response.content)]
