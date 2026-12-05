"""A08: webhook API, team-scoped recipients, signed delivery, retries, SSRF and races.

Database tests run the real application over TCP against PostgreSQL. Receivers are local loopback
servers that record raw request bytes; DNS answers are supplied by a fake resolver.
"""

import asyncio
import dataclasses
import hashlib
import hmac
import ipaddress
import os
import socket
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

import httpcore
import httpx
import pytest
import uvicorn

from gatehouse.config import Settings
from gatehouse.db.transactions import make_pool, transaction
from gatehouse.events.store import lock_event_for_write
from gatehouse.ids import new_id
from gatehouse.main import create_app
from gatehouse.orders.expiry import expire_due_batch
from gatehouse.webhooks import delivery, destinations
from gatehouse.webhooks.destinations import InvalidDestination, forbidden_address, parse_url
from gatehouse.webhooks.secrets import SecretBox
from gatehouse.webhooks.worker import backoff_seconds, claim_due, finish
from test_attendees import scan
from test_events import new_event, new_ticket, publish
from test_finance import finance_reconcile, join as wait_join, refund
from test_identity import add_member, assert_error, create_org, headers, register
from test_orders import (  # noqa: F401
    cancel, create, created, line, order_path, pay, pause_worker, query, reconcile, set_overdue, shop,
    synthetic_buyers, DECLINE,
)
from test_teams import joined, leave, make_team, staff_member, world  # noqa: F401
from webhook_support import LocalCA, Receiver

pytestmark = pytest.mark.anyio


def db(test):
    """Database tests run only in the Compose test service."""
    skip = pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service.")
    return pytest.mark.database(skip(test))


ALL_EVENTS = ["order.paid", "order.refunded", "ticket.checked_in", "waitlist.promoted", "event.cancelled"]
ALLOWED = ("receiver.test", "pinned.test", "secure.test", "wrong.test", "slow.test")
RETRY_BASE = 0.25


# ---- Infrastructure ----

@pytest.fixture
def dns(monkeypatch):
    answers = {host: ["127.0.0.1"] for host in ALLOWED}
    calls = []

    async def resolve(host, port):
        calls.append(host)
        if host not in answers:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        value = answers[host]
        return list(value() if callable(value) else value)

    monkeypatch.setattr(destinations, "resolve", resolve)
    answers["_calls"] = calls
    return answers


def a08_settings(**changes):
    return dataclasses.replace(
        Settings.from_env(), webhook_retry_base_seconds=RETRY_BASE, webhook_allowed_hosts=ALLOWED, **changes,
    )


@asynccontextmanager
async def serve(settings):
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
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", timeout=15,
                limits=httpx.Limits(max_connections=80, max_keepalive_connections=80),
            ) as client:
                yield client, app
        finally:
            server.should_exit = True
            await task


@pytest.fixture
async def tcp(dns):
    """Overrides the A04 fixture: the same TCP server with A08 test settings."""
    settings = a08_settings()
    async with serve(settings) as (client, _), make_pool(settings, name="gatehouse-test", max_size=4) as pool:
        yield client, pool


@pytest.fixture
def pause_webhooks(monkeypatch):
    async def idle(_worker):
        await asyncio.Event().wait()

    monkeypatch.setattr("gatehouse.main.run_webhooks", idle)


@pytest.fixture
async def receiver():
    async with Receiver() as server:
        yield server


def hooks_url(org):
    return f"/api/orgs/{org['id']}/webhooks"


async def subscribe(client, org, actor, url, events=None):
    response = await client.post(hooks_url(org), headers=headers(actor), json={"url": url, "events": events or ALL_EVENTS})
    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == {"webhook", "secret"}
    return body["webhook"], body["secret"]


def target(receiver, host="receiver.test", path="/hook"):
    return f"http://{host}:{receiver.port}{path}"


async def history(client, org, actor, webhook, **params):
    response = await client.get(f"{hooks_url(org)}/{webhook['id']}/deliveries", headers=headers(actor), params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def captured(pool, webhook):
    """Logical deliveries for one subscription: (outbox_id, topic, event_id)."""
    return await query(pool, """
        SELECT d.outbox_id, d.topic, o.payload->>'event_id' FROM webhook_deliveries d
        JOIN outbox o ON o.id = d.outbox_id WHERE d.subscription_id = %s ORDER BY d.id
    """, (webhook["id"],))


async def settled(pool, webhook=None, timeout=20):
    """Wait until no delivery (optionally of one subscription) is pending."""
    async with asyncio.timeout(timeout):
        while True:
            ((pending,),) = await query(pool, """
                SELECT count(*) FROM webhook_deliveries WHERE status = 'pending' AND (%s::text IS NULL OR subscription_id = %s)
            """, (webhook and webhook["id"], webhook and webhook["id"]))
            if not pending:
                return
            await asyncio.sleep(0.05)


def verify(request, secret):
    timestamp = request.headers["x-gatehouse-timestamp"]
    expected = "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + request.body, hashlib.sha256).hexdigest()
    assert hmac.compare_digest(request.headers["x-gatehouse-signature"], expected)
    assert timestamp.isdigit() and abs(int(timestamp) - time.time()) < 30
    return request.json()


async def paid_order(client, event, buyer, ticket, quantity=1):
    order = created(await create(client, event, buyer, line(ticket, quantity)))
    if order["order"]["status"] == "paid":
        return order
    response = await pay(client, order["order"], buyer)
    assert response.status_code == 200, response.text
    return response.json()


async def shop_event(client, org, owner, *, price=1000, quantity=50, **fields):
    path, _ = await new_event(client, f"/api/orgs/{org['id']}/events", owner, **fields)
    ticket = (await new_ticket(client, path, owner, price_cents=price, quantity=quantity))["id"]
    return path, await publish(client, path, owner), ticket


# ---- URL parsing and address policy (no database) ----

@pytest.mark.parametrize("url", [
    "ftp://example.com/", "file:///etc/passwd", "gopher://example.com", "javascript:alert(1)", "//example.com/x",
    "http://user:pass@example.com/", "http://user@example.com/", "http://example.com@127.0.0.1/",
    "http://exa%6dple.com/", "http://127.0.0.1%2f/", "http://[::1%25eth0]/", "http://example.com/#frag",
    "http://example.com./", "http://EXAMPLE.com../", "http://2130706433/", "http://0x7f000001/", "http://0177.0.0.1/",
    "http://127.1/", "http://127.0.0.01/", "http://0x7f.0.0.1/", "http://1.2.3.4.5/", "http://256.1.1.1/",
    "http://exam ple.com/", "http://example.com\\@evil/", "http://exämple.com/", "http:///path", "http://:80/",
    "http://example.com:/", "http://example.com:0/", "http://example.com:65536/", "http://example.com:080/",
    "http://-bad.com/", "http://bad-.com/", "http://a..b/", "http://[::1/", "http://[zz::1]/", "http://example.com\t/",
    "http://example.com/\n", "", "h" * 2049, "http:example.com",
])
def test_rejects_ambiguous_and_unsafe_urls(url):
    with pytest.raises(InvalidDestination):
        parse_url(url)


def test_parses_safe_urls_and_preserves_host_and_target():
    parsed = parse_url("HTTPS://Receiver.Example.COM:8443/hooks/a%20b?x=1&y=%2F")
    assert (parsed.scheme, parsed.host, parsed.port, parsed.target) == ("https", "receiver.example.com", 8443, "/hooks/a%20b?x=1&y=%2F")
    assert parsed.host_header == "receiver.example.com:8443"
    assert parse_url("http://example.com").target == "/"
    assert parse_url("https://example.com/").host_header == "example.com"
    v6 = parse_url("http://[2606:4700::1111]:8080/x")
    assert v6.host == "2606:4700::1111" and v6.host_header == "[2606:4700::1111]:8080"
    assert parse_url("http://93.184.216.34/").literal == ipaddress.ip_address("93.184.216.34")


@pytest.mark.parametrize("address", [
    "127.0.0.1", "127.255.255.254", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "169.254.170.2",
    "100.100.100.200", "192.0.0.192", "100.64.0.1", "0.0.0.0", "255.255.255.255", "224.0.0.1", "240.0.0.1",
    "198.18.0.1", "192.0.2.1", "::1", "::", "fe80::1", "fd00:ec2::254", "fc00::1", "ff02::1", "::ffff:127.0.0.1",
    "::ffff:169.254.169.254", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "2002:7f00:1::", "2001::1", "::127.0.0.1",
    "fe80::1%eth0", "fec0::1",
])
def test_forbidden_addresses(address):
    assert forbidden_address(ipaddress.ip_address(address))


@pytest.mark.parametrize("address", ["93.184.216.34", "1.1.1.1", "2606:4700::1111", "::ffff:93.184.216.34"])
def test_public_addresses_are_allowed(address):
    assert not forbidden_address(ipaddress.ip_address(address))


async def test_timed_out_dns_keeps_its_bounded_worker_slot(monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []

    def lookup(host, port, *args):
        calls.append(host)
        started.set()
        release.wait(2)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]

    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(destinations, "_dns_executor", executor)
        monkeypatch.setattr(destinations, "_dns_slots", threading.BoundedSemaphore(1))
        monkeypatch.setattr(destinations, "DNS_TIMEOUT_SECONDS", 0.1)
        monkeypatch.setattr(socket, "getaddrinfo", lookup)
        target_url = parse_url("https://receiver.example/")
        try:
            with pytest.raises(destinations.ResolutionUnavailable):
                await destinations.check_registration(target_url, ())
            assert started.is_set()
            with pytest.raises(destinations.ResolutionUnavailable):
                await destinations.check_registration(target_url, ())
            assert calls == [target_url.host]
        finally:
            release.set()
    with ThreadPoolExecutor(max_workers=1) as fresh_executor:
        monkeypatch.setattr(destinations, "_dns_executor", fresh_executor)
        assert await destinations.validated_addresses(target_url, ()) == [ipaddress.ip_address("93.184.216.34")]


async def test_allowlist_is_exact_and_case_insensitive(dns):
    dns["sub.receiver.test"] = ["127.0.0.1"]
    dns["receiver.test.evil"] = ["127.0.0.1"]
    dns["mixed.example"] = ["93.184.216.34", "10.0.0.5"]
    dns["public.example"] = ["93.184.216.34", "2606:4700::1111"]
    allowed = ("receiver.test",)
    assert await destinations.validated_addresses(parse_url("http://RECEIVER.Test:9/"), allowed)
    for url in ("http://sub.receiver.test/", "http://receiver.test.evil/", "http://mixed.example/", "http://127.0.0.1/"):
        with pytest.raises(InvalidDestination):
            await destinations.validated_addresses(parse_url(url), allowed)
    assert [str(a) for a in await destinations.validated_addresses(parse_url("http://public.example/"), ())] == [
        "93.184.216.34", "2606:4700::1111"]
    # An allowlisted IP literal string is an exact host match too; other spellings are not.
    assert await destinations.validated_addresses(parse_url("http://127.0.0.1/"), ("127.0.0.1",))


def test_default_settings(monkeypatch):
    monkeypatch.delenv("WEBHOOK_RETRY_BASE_SECONDS", raising=False)
    monkeypatch.delenv("WEBHOOK_ALLOWED_HOSTS", raising=False)
    if not os.path.exists(os.environ.get("DB_PASSWORD_FILE", "/run/gatehouse/app-password")):
        pytest.skip("Credentials are mounted only in the Compose test service.")
    settings = Settings.from_env()
    assert settings.webhook_retry_base_seconds == 2 and settings.webhook_allowed_hosts == ()
    assert [backoff_seconds(2, n) for n in (1, 2, 3, 4)] == [2, 4, 8, 16]
    monkeypatch.setenv("WEBHOOK_ALLOWED_HOSTS", " Receiver.Test ,, b.example ")
    assert Settings.from_env().webhook_allowed_hosts == ("receiver.test", "b.example")


# ---- A. Endpoint contracts ----

@db
async def test_endpoint_contracts_pagination_and_precedence(shop, receiver, dns):
    client, pool, owner, org = shop
    staff = await staff_member(client, org, owner)
    outsider = await register(client)
    other_owner = await register(client)
    other_org = await create_org(client, other_owner)
    url = target(receiver)

    webhook, secret = await subscribe(client, org, owner, url, ["order.paid", "order.paid", "event.cancelled"])
    assert set(webhook) == {"id", "org", "url", "events", "scope", "created_by", "created_at"}
    assert webhook["events"] == ["order.paid", "event.cancelled"] and webhook["url"] == url
    assert webhook["scope"] == "organization" and webhook["created_by"] == owner["user"]["id"]
    assert secret.startswith("whsec_") and len(secret) > 40
    second, _ = await subscribe(client, org, owner, url)
    third, _ = await subscribe(client, org, owner, url)
    # The secret is never returned again and is not stored in plaintext.
    listed = await client.get(hooks_url(org), headers=headers(owner), params={"limit": 2})
    assert listed.status_code == 200 and set(listed.json()) == {"items", "next_cursor"}
    assert secret not in listed.text and "secret" not in listed.text
    assert [w["id"] for w in listed.json()["items"]] == [webhook["id"], second["id"]]
    rest = await client.get(hooks_url(org), headers=headers(owner), params={"cursor": listed.json()["next_cursor"]})
    assert [w["id"] for w in rest.json()["items"]] == [third["id"]] and rest.json()["next_cursor"] is None
    ((stored,),) = await query(pool, "SELECT secret_ciphertext FROM webhook_subscriptions WHERE id = %s", (webhook["id"],))
    assert secret.encode() not in bytes(stored)
    # Cursors are bound to the caller, the organization and the resource.
    cursor = listed.json()["next_cursor"]
    other_admin = await staff_member(client, org, owner)
    response = await client.patch(f"/api/orgs/{org['id']}/members/{other_admin['user']['id']}",
                                  headers=headers(owner), json={"role": "owner"})
    assert response.status_code == 200
    assert_error(await client.get(hooks_url(org), headers=headers(other_admin), params={"cursor": cursor}), 400, "validation_error")
    assert_error(await client.get(f"/api/orgs/{org['id']}/ledger", headers=headers(owner), params={"cursor": cursor}),
                 400, "validation_error")
    assert_error(await client.get(hooks_url(org), headers=headers(owner), params={"cursor": cursor[:-2] + "AA"}),
                 400, "validation_error")
    for limit in ("0", "-1", "abc"):
        assert_error(await client.get(hooks_url(org), headers=headers(owner), params={"limit": limit}), 400, "validation_error")
    assert len((await client.get(hooks_url(org), headers=headers(owner), params={"limit": "1000"})).json()["items"]) == 3

    # Invalid bodies are 400 for an authorized caller; never 422 or 500.
    for body in ({}, {"url": url}, {"events": ["order.paid"]}, {"url": url, "events": []},
                 {"url": url, "events": ["order.created"]}, {"url": url, "events": "order.paid"},
                 {"url": url, "events": [1]}, {"url": 5, "events": ["order.paid"]},
                 {"url": url, "events": ["order.paid"], "secret": "x"}, {"url": "ftp://x.test/", "events": ["order.paid"]},
                 {"url": "http://127.0.0.1/", "events": ["order.paid"]}, [], 7):
        assert_error(await client.post(hooks_url(org), headers=headers(owner), json=body), 400, "validation_error")
    raw = {**headers(owner), "Content-Type": "application/json"}
    for content in (b"{", b'{"url":"a","url":"b","events":["order.paid"]}', b"\xff", b"NaN"):
        assert_error(await client.post(hooks_url(org), headers=raw, content=content), 400, "validation_error")
    assert_error(await client.post(hooks_url(org), headers=headers(owner), content=b"x"), 400, "unsupported_media_type")
    assert_error(await client.post(hooks_url(org), headers={**raw}, content=b"x" * 20000), 413, "payload_too_large")

    # Precedence: 401 -> 404 (membership) -> 403 (no lead authority) -> 404 (webhook) -> 400.
    bad = {"url": "nope", "events": []}
    assert_error(await client.post(hooks_url(org), json=bad), 401, "unauthenticated")
    assert_error(await client.post(hooks_url(org), headers=headers(outsider), json=bad), 404, "not_found")
    assert_error(await client.post(hooks_url(org), headers=headers(staff), json=bad), 403, "forbidden")
    assert_error(await client.post("/api/orgs/not-an-id/webhooks", headers=headers(owner), json=bad), 404, "not_found")
    item = f"{hooks_url(org)}/{webhook['id']}"
    for method, path in (("GET", hooks_url(org)), ("DELETE", item), ("GET", item + "/deliveries")):
        assert_error(await client.request(method, path), 401, "unauthenticated")
        assert_error(await client.request(method, path, headers=headers(outsider)), 404, "not_found")
        assert_error(await client.request(method, path, headers=headers(staff)), 403, "forbidden")
    foreign, _ = await subscribe(client, other_org, other_owner, url)
    for path in (f"{hooks_url(org)}/{foreign['id']}", f"{hooks_url(org)}/{new_id()}", f"{hooks_url(org)}/bad"):
        assert_error(await client.delete(path, headers=headers(owner)), 404, "not_found")
        assert_error(await client.get(path + "/deliveries", headers=headers(owner)), 404, "not_found")
    assert_error(await client.get(f"{hooks_url(other_org)}/{foreign['id']}/deliveries", headers=headers(owner)), 404, "not_found")
    assert_error(await client.get(item + "/deliveries", headers=headers(owner), params={"cursor": "x"}), 400, "validation_error")
    assert_error(await client.put(item, headers=headers(owner)), 404, "not_found")

    assert await history(client, org, owner, webhook) == {"items": [], "next_cursor": None}
    deleted = await client.delete(item, headers=headers(owner))
    assert deleted.status_code == 204 and deleted.content == b""
    assert_error(await client.delete(item, headers=headers(owner)), 404, "not_found")
    assert_error(await client.get(item + "/deliveries", headers=headers(owner)), 404, "not_found")
    assert webhook["id"] not in (await client.get(hooks_url(org), headers=headers(owner))).text
    assert await query(pool, "SELECT secret_ciphertext IS NULL FROM webhook_subscriptions WHERE id = %s",
                       (webhook["id"],)) == [(True,)]


# ---- B. Team scope for management and visibility ----

@db
async def test_lead_ownership_visibility_and_role_changes(world, receiver):
    client, org, owner, users, teams = world.client, world.org, world.owner, world.users, world.teams
    music_lead, sports_lead = users["music_lead"], users["sports_lead"]
    url = target(receiver)
    owner_hook, _ = await subscribe(client, org, owner, url)
    music_hook, _ = await subscribe(client, org, music_lead, url)
    sports_hook, _ = await subscribe(client, org, sports_lead, url)
    assert music_hook["scope"] == "lead" and music_hook["created_by"] == music_lead["user"]["id"]

    async def listed(actor):
        response = await client.get(hooks_url(org), headers=headers(actor))
        assert response.status_code == 200, response.text
        return [w["id"] for w in response.json()["items"]]

    assert await listed(owner) == [owner_hook["id"], music_hook["id"], sports_hook["id"]]
    assert await listed(music_lead) == [music_hook["id"]]
    assert await listed(sports_lead) == [sports_hook["id"]]
    for other in (owner_hook, sports_hook):
        assert_error(await client.delete(f"{hooks_url(org)}/{other['id']}", headers=headers(music_lead)), 404, "not_found")
        assert_error(await client.get(f"{hooks_url(org)}/{other['id']}/deliveries", headers=headers(music_lead)), 404, "not_found")
    await history(client, org, music_lead, music_hook)
    for name in ("flat", "toronto", "music", "multi"):
        assert_error(await client.get(hooks_url(org), headers=headers(users[name])), 403, "forbidden")
        assert_error(await client.post(hooks_url(org), headers=headers(users[name]), json={"url": url, "events": ["order.paid"]}),
                     403, "forbidden")
    assert_error(await client.get(hooks_url(org), headers=headers(users["outsider"])), 404, "not_found")

    # A former lead keeps the subscription but cannot manage it; reinstatement restores access.
    assert (await leave(client, org, owner, teams["M"], music_lead)).status_code == 204
    await joined(client, org, owner, teams["T"], music_lead, "member")
    assert_error(await client.get(hooks_url(org), headers=headers(music_lead)), 403, "forbidden")
    assert_error(await client.get(f"{hooks_url(org)}/{music_hook['id']}/deliveries", headers=headers(music_lead)), 403, "forbidden")
    assert music_hook["id"] in await listed(owner)
    await joined(client, org, owner, teams["M"], music_lead, "lead")
    assert await listed(music_lead) == [music_hook["id"]]

    # Promotion to owner grants management of everything but keeps the subscription's scope.
    response = await client.patch(f"/api/orgs/{org['id']}/members/{music_lead['user']['id']}",
                                  headers=headers(owner), json={"role": "owner"})
    assert response.status_code == 200
    assert await listed(music_lead) == [owner_hook["id"], music_hook["id"], sports_hook["id"]]
    assert (await query(world.pool, "SELECT scope FROM webhook_subscriptions WHERE id = %s", (music_hook["id"],))) == [("lead",)]
    # An owner-created subscription stays organization-wide after its creator is demoted.
    promoted_hook, _ = await subscribe(client, org, music_lead, url)
    assert promoted_hook["scope"] == "organization"
    response = await client.patch(f"/api/orgs/{org['id']}/members/{music_lead['user']['id']}",
                                  headers=headers(owner), json={"role": "staff"})
    assert response.status_code == 200
    # As a lead again, they see only creator-scoped rows they created, not the organization-wide one.
    assert await listed(music_lead) == [music_hook["id"]]
    assert_error(await client.delete(f"{hooks_url(org)}/{promoted_hook['id']}", headers=headers(music_lead)), 404, "not_found")
    # Owners delete any webhook; a lead deletes their own.
    assert (await client.delete(f"{hooks_url(org)}/{sports_hook['id']}", headers=headers(owner))).status_code == 204
    assert (await client.delete(f"{hooks_url(org)}/{music_hook['id']}", headers=headers(music_lead))).status_code == 204
    assert await listed(owner) == [owner_hook["id"], promoted_hook["id"]]


# ---- B/C. Recipient eligibility captured at event time ----

@db
async def test_event_time_eligibility_matrix_and_permission_changes(world, receiver):
    client, pool, org, owner, users, teams = world.client, world.pool, world.org, world.owner, world.users, world.teams
    url = target(receiver)
    buyer = users["buyer"]
    hooks = {
        "owner": (await subscribe(client, org, owner, url, ["order.paid"]))[0],
        "music_lead": (await subscribe(client, org, users["music_lead"], url, ["order.paid"]))[0],
        "sports_lead": (await subscribe(client, org, users["sports_lead"], url, ["order.paid"]))[0],
        "music_refunds": (await subscribe(client, org, users["music_lead"], url, ["order.refunded"]))[0],
    }

    async def fire(name):
        return (await paid_order(client, world.events[name], buyer, world.tickets[name]))["order"]["id"]

    async def received(hook):
        return [event_id for _, _, event_id in await captured(pool, hooks[hook])]

    for name in ("none", "T", "M", "J", "S", "V"):
        await fire(name)
    ev = {name: event["id"] for name, event in world.events.items()}
    assert await received("owner") == [ev[n] for n in ("none", "T", "M", "J", "S", "V")]
    # Leads receive their led subtree only: never parent, sibling, unrelated or unassigned events.
    assert await received("music_lead") == [ev["M"], ev["J"]]
    assert await received("sports_lead") == [ev["S"]]
    assert await received("music_refunds") == []

    # Lead membership removed: the subscription remains but captures nothing new.
    assert (await leave(client, org, owner, teams["M"], users["music_lead"])).status_code == 204
    await joined(client, org, owner, teams["T"], users["music_lead"], "member")
    await fire("J")
    await fire("M")
    assert await received("music_lead") == [ev["M"], ev["J"]]
    # Reinstatement resumes future deliveries without replaying missed events.
    await joined(client, org, owner, teams["M"], users["music_lead"], "lead")
    await fire("J")
    assert await received("music_lead") == [ev["M"], ev["J"], ev["J"]]
    assert len(await received("owner")) == 9

    # Reparenting J under S moves future J events from the music lead to the sports lead.
    response = await client.patch(f"/api/orgs/{org['id']}/teams/{teams['J']['id']}", headers=headers(owner),
                                  json={"parent_team_id": teams["S"]["id"]})
    assert response.status_code == 200, response.text
    await fire("J")
    assert await received("music_lead") == [ev["M"], ev["J"], ev["J"]]
    assert await received("sports_lead") == [ev["S"], ev["J"]]

    # Reassigning event M to team V removes it from the music lead's future scope.
    response = await client.patch(world.path("M"), headers=headers(owner), json={"team_id": teams["V"]["id"]})
    assert response.status_code == 200, response.text
    await fire("M")
    assert await received("music_lead") == [ev["M"], ev["J"], ev["J"]]

    # Promotion to owner does not widen a lead-created subscription.
    response = await client.patch(f"/api/orgs/{org['id']}/members/{users['sports_lead']['user']['id']}",
                                  headers=headers(owner), json={"role": "owner"})
    assert response.status_code == 200
    await fire("V")
    await fire("S")
    assert await received("sports_lead") == [ev["S"], ev["J"], ev["S"]]

    # Organization removal keeps the row (owner-visible), inactive until valid lead authority returns.
    response = await client.patch(f"/api/orgs/{org['id']}/members/{users['sports_lead']['user']['id']}",
                                  headers=headers(owner), json={"role": "staff"})
    assert response.status_code == 200
    removed = await client.delete(f"/api/orgs/{org['id']}/members/{users['sports_lead']['user']['id']}", headers=headers(owner))
    assert removed.status_code == 204, removed.text
    await fire("S")
    assert await received("sports_lead") == [ev["S"], ev["J"], ev["S"]]
    assert hooks["sports_lead"]["id"] in (await client.get(hooks_url(org), headers=headers(owner))).text
    await add_member(client, org, owner, users["sports_lead"])
    await joined(client, org, owner, teams["S"], users["sports_lead"], "lead")
    await fire("S")
    assert await received("sports_lead") == [ev["S"], ev["J"], ev["S"], ev["S"]]
    # No retrospective delivery: a new subscription captures none of the earlier events.
    late, _ = await subscribe(client, org, owner, url, ["order.paid"])
    assert await captured(pool, late) == []
    await settled(pool)
    ((failed,),) = await query(pool, """
        SELECT count(*) FROM webhook_deliveries d JOIN webhook_subscriptions s ON s.id = d.subscription_id
        WHERE s.organization_id = %s AND d.status <> 'succeeded'
    """, (org["id"],))
    assert failed == 0
    # Delivery history visibility follows subscription visibility.
    page = await history(client, org, users["music_lead"], hooks["music_lead"])
    assert len(page["items"]) == 3 and all(item["webhook_id"] == hooks["music_lead"]["id"] for item in page["items"])


# ---- C. Payloads and signatures for all five event types ----

@db
async def test_all_event_types_payloads_signatures_and_secrecy(shop, receiver):
    client, pool, owner, org = shop
    webhook, secret = await subscribe(client, org, owner, target(receiver))
    path, event = await new_event(client, f"/api/orgs/{org['id']}/events", owner)
    priced = (await new_ticket(client, path, owner, name="Priced", price_cents=1500, quantity=5))["id"]
    free = (await new_ticket(client, path, owner, name="Free", price_cents=0, quantity=1))["id"]
    single = (await new_ticket(client, path, owner, name="Single", price_cents=700, quantity=1))["id"]
    event = await publish(client, path, owner)
    buyers = [await register(client) for _ in range(5)]
    codes = []

    first = await paid_order(client, event, buyers[0], priced, 2)                      # order.paid
    second = await paid_order(client, event, buyers[1], free)                          # zero-price order.paid
    codes += [t["code"] for t in first["tickets"] + second["tickets"]]
    assert (await wait_join(client, event, free, buyers[2])).status_code == 201
    refunded = await refund(client, org, first["order"], owner, [first["tickets"][0]["id"]])  # order.refunded
    assert refunded.status_code == 201, refunded.text
    # Refunding the free ticket promotes the waiter into a paid free order (two more messages).
    assert (await refund(client, org, second["order"], owner, [second["tickets"][0]["id"]])).status_code == 201
    hold = created(await create(client, event, buyers[3], line(single)))
    assert (await wait_join(client, event, single, buyers[4])).status_code == 201
    assert (await cancel(client, hold["order"], buyers[3])).status_code == 200          # pending waitlist.promoted
    checked = await scan(client, path, owner, first["tickets"][1]["code"])             # ticket.checked_in
    assert checked.status_code == 200, checked.text
    assert (await client.post(path + "/cancel", headers=headers(owner))).status_code == 200  # event.cancelled
    rows = await query(pool, "SELECT id, topic FROM outbox WHERE organization_id = %s ORDER BY created_at, id", (org["id"],))
    assert sorted({topic for _, topic in rows}) == sorted(ALL_EVENTS)
    await receiver.wait(len(rows))
    await settled(pool, webhook)
    await asyncio.sleep(0.3)
    assert len(receiver.requests) == len(rows)
    by_id = {}
    for request in receiver.requests:
        assert request.method == "POST" and request.target == "/hook"
        assert request.headers["host"] == f"receiver.test:{receiver.port}"
        assert request.headers["content-type"] == "application/json"
        body = verify(request, secret)
        assert set(body) == {"id", "type", "created_at", "data"} and body["created_at"].endswith("Z")
        by_id[body["id"]] = body
        text = request.body.decode()
        assert not any(code in text for code in codes)
        for forbidden in ('"code"', "holder_email", "holder_name", secret, "card_number", "password", "token"):
            assert forbidden not in text
        bad = hmac.new(b"wrong", request.headers["x-gatehouse-timestamp"].encode() + b"." + request.body, hashlib.sha256)
        assert request.headers["x-gatehouse-signature"] != "sha256=" + bad.hexdigest()
    assert {message_id: body["type"] for message_id, body in by_id.items()} == dict(rows)

    kinds = {}
    for body in by_id.values():
        kinds.setdefault(body["type"], []).append(body["data"])
    order_keys = {"id", "user", "event", "items", "total_cents", "status", "expires_at", "created_at",
                  "subtotal_cents", "discount_cents", "fees_cents", "tax_cents"}
    for data in kinds["order.paid"]:
        assert set(data["order"]) == order_keys and data["order"]["status"] == "paid"
        assert data["order_id"] == data["order"]["id"] and data["event_id"] == event["id"]
    assert sorted(d["order"]["total_cents"] for d in kinds["order.paid"]) == [0, 0, 3000]
    for data in kinds["order.refunded"]:
        assert set(data["refund"]) == {"id", "order", "ticket_ids", "amount_cents", "created_at"}
        assert set(data["order"]) == order_keys and data["refund"]["id"] == data["refund_id"]
    assert sorted((d["reason"], d["amount_cents"]) for d in kinds["order.refunded"]) == [
        ("event_cancelled", 0), ("event_cancelled", 1500), ("refund", 0), ("refund", 1500)]
    assert sorted(d["order"]["status"] for d in kinds["waitlist.promoted"]) == ["paid", "pending"]
    assert all(set(d["order"]) == order_keys and d["status"] == d["order"]["status"] for d in kinds["waitlist.promoted"])
    ((check,),) = [kinds["ticket.checked_in"]]
    assert set(check["ticket"]) == {"id", "event", "order", "ticket_type", "status", "unit_price_cents", "created_at", "checked_in_at"}
    assert check["ticket"]["status"] == "checked_in" and check["ticket"]["checked_in_at"] == check["checked_in_at"]
    ((cancelled,),) = [kinds["event.cancelled"]]
    assert cancelled["event"]["id"] == event["id"] and cancelled["event"]["status"] == "cancelled"
    assert cancelled["refunded_orders"] == 2 and cancelled["cancelled_orders"] == 1
    page = await history(client, org, owner, webhook, limit=100)
    assert len(page["items"]) == len(rows)
    assert all(item["status_code"] == 204 and item["outcome"] == "succeeded" and item["attempt"] == 1 for item in page["items"])
    assert set(page["items"][0]) == {"id", "webhook_id", "event_id", "event_type", "attempt", "status_code", "outcome",
                                     "error", "created_at", "completed_at"}
    await finance_reconcile(pool, org)


# ---- C. Retries, timing, redirects, timeouts, deletion ----

async def attempts_of(pool, webhook):
    return await query(pool, """
        SELECT a.attempt, a.status_code, a.outcome, a.error, a.created_at, a.completed_at
        FROM webhook_attempts a WHERE a.subscription_id = %s ORDER BY a.attempt
    """, (webhook["id"],))


async def finished_attempts(pool, *webhooks, timeout=12):
    """Wait until each subscription has at least one attempt and none is still in progress."""
    async with asyncio.timeout(timeout):
        while True:
            rows = [await attempts_of(pool, webhook) for webhook in webhooks]
            if all(rows) and all(row[2] != "in_progress" for attempts in rows for row in attempts):
                return rows
            await asyncio.sleep(0.05)


@db
async def test_retry_backoff_max_attempts_and_stable_bytes(shop, receiver):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner)
    webhook, secret = await subscribe(client, org, owner, target(receiver), ["order.paid"])
    receiver.behavior = lambda request: (500, "", 0)
    await paid_order(client, event, await register(client), ticket)
    await receiver.wait(5, timeout=20)
    await settled(pool, webhook)
    await asyncio.sleep(RETRY_BASE * 2 ** 4 + 0.5)  # Longer than a sixth retry would wait.
    assert len(receiver.requests) == 5
    bodies = {request.body for request in receiver.requests}
    assert len(bodies) == 1
    ids = {verify(request, secret)["id"] for request in receiver.requests}
    assert len(ids) == 1
    rows = await attempts_of(pool, webhook)
    assert [(n, code, outcome, error) for n, code, outcome, error, _, _ in rows] == [
        (n, 500, "failed", "http_status") for n in range(1, 6)]
    for (n, *_, completed), (_, _, _, _, started, _) in zip(rows, rows[1:]):
        gap = (started - completed).total_seconds()
        assert backoff_seconds(RETRY_BASE, n) - 0.01 <= gap <= backoff_seconds(RETRY_BASE, n) + 0.6, (n, gap)
    assert await query(pool, "SELECT status, attempts FROM webhook_deliveries WHERE subscription_id = %s",
                       (webhook["id"],)) == [("failed", 5)]
    items = (await history(client, org, owner, webhook))["items"]
    assert [item["status_code"] for item in items] == [500] * 5 and len({i["event_id"] for i in items}) == 1

    # A 2xx after failures stops retrying.
    receiver.requests.clear()
    replies = iter([(503, "", 0), (200, "", 0)])
    receiver.behavior = lambda request: next(replies, (200, "", 0))
    await paid_order(client, event, await register(client), ticket)
    await receiver.wait(2)
    await asyncio.sleep(1.5)
    assert len(receiver.requests) == 2 and receiver.requests[0].body == receiver.requests[1].body
    assert await query(pool, """
        SELECT status, attempts FROM webhook_deliveries WHERE subscription_id = %s ORDER BY id DESC LIMIT 1
    """, (webhook["id"],)) == [("succeeded", 2)]


@db
async def test_redirect_timeout_unreachable_and_large_responses(shop, dns):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner)
    async with Receiver() as redirector, Receiver() as elsewhere, Receiver() as stalled, Receiver() as chatty:
        redirector.behavior = lambda r: (302, f"Location: http://receiver.test:{elsewhere.port}/hook\r\n", 0)
        stalled.behavior = lambda r: (200, "", None)
        chatty.behavior = lambda r: (200, "X-Fill: " + "a" * 8000 + "\r\n", 0)
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        dead_port = closed.getsockname()[1]
        closed.close()
        redirect_hook, _ = await subscribe(client, org, owner, target(redirector), ["order.paid"])
        slow_hook, _ = await subscribe(client, org, owner, target(stalled, "slow.test"), ["order.paid"])
        dead_hook, _ = await subscribe(client, org, owner, f"http://receiver.test:{dead_port}/x", ["order.paid"])
        chatty_hook, _ = await subscribe(client, org, owner, target(chatty), ["order.paid"])
        started = time.monotonic()
        await paid_order(client, event, await register(client), ticket)
        assert time.monotonic() - started < 2  # The triggering request does not wait for receivers.
        await stalled.wait(1)
        async with asyncio.timeout(12):
            while not (await attempts_of(pool, slow_hook)) or (await attempts_of(pool, slow_hook))[0][2] == "in_progress":
                await asyncio.sleep(0.05)
        (n, code, outcome, error, created_at, completed_at), *_ = await attempts_of(pool, slow_hook)
        assert (n, code, outcome, error) == (1, None, "failed", "timeout")
        assert 4.9 <= (completed_at - created_at).total_seconds() <= 5.6
        first = (await attempts_of(pool, redirect_hook))[0]
        assert first[1:4] == (302, "failed", "redirect") and elsewhere.requests == []
        assert (await attempts_of(pool, dead_hook))[0][1:4] == (None, "failed", "connection_error")
        assert (await attempts_of(pool, chatty_hook))[0][1:4] == (200, "succeeded", None)
        items = (await history(client, org, owner, slow_hook))["items"]
        assert items[0]["status_code"] is None and items[0]["error"] == "timeout"
        for hook in (redirect_hook, slow_hook, dead_hook):
            assert (await client.delete(f"{hooks_url(org)}/{hook['id']}", headers=headers(owner))).status_code == 204


@db
async def test_deletion_cancels_scheduled_attempts_and_prevents_capture(shop, receiver):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner)
    receiver.behavior = lambda r: (500, "", 0)
    webhook, _ = await subscribe(client, org, owner, target(receiver), ["order.paid"])
    await paid_order(client, event, await register(client), ticket)
    await receiver.wait(2)
    assert (await client.delete(f"{hooks_url(org)}/{webhook['id']}", headers=headers(owner))).status_code == 204
    await asyncio.sleep(RETRY_BASE * 8 + 1)
    assert len(receiver.requests) == 2
    assert await query(pool, "SELECT status FROM webhook_deliveries WHERE subscription_id = %s", (webhook["id"],)) == [("cancelled",)]
    await paid_order(client, event, await register(client), ticket)
    assert len(await captured(pool, webhook)) == 1


# ---- D. SSRF at registration and delivery ----

@db
async def test_registration_returns_retryable_error_when_resolver_is_unavailable(shop, dns):
    client, _, owner, org = shop

    def unavailable():
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary DNS failure")

    dns["receiver.example"] = unavailable
    response = await client.post(hooks_url(org), headers=headers(owner),
                                 json={"url": "https://receiver.example/", "events": ["order.paid"]})
    assert_error(response, 503, "service_unavailable")
    assert (await client.get(hooks_url(org), headers=headers(owner))).json()["items"] == []


@db
async def test_registration_ssrf_rules(shop, dns):
    client, _, owner, org = shop
    dns.update({
        "internal.example": ["10.1.2.3"], "meta.example": ["169.254.169.254"], "mixed.example": ["93.184.216.34", "127.0.0.1"],
        "mapped.example": ["::ffff:127.0.0.1"], "v6local.example": ["fe80::1"], "public.example": ["93.184.216.34"],
        "receiver.test.example": ["10.0.0.1"],
    })
    rejected = [
        "http://internal.example/", "http://meta.example/", "http://mixed.example/", "http://mapped.example/",
        "http://v6local.example/", "http://127.0.0.1:8080/", "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/", "http://[::ffff:169.254.169.254]/", "http://[fd00:ec2::254]/", "http://10.0.0.1/",
        "http://receiver.test.example/", "http://localhost.test@receiver.test/", "http://2130706433/",
    ]
    for url in rejected:
        assert_error(await client.post(hooks_url(org), headers=headers(owner), json={"url": url, "events": ["order.paid"]}),
                     400, "validation_error")
    for url in ("https://public.example/hook", "http://RECEIVER.TEST:9/x", "https://unresolvable.example/hook",
                "http://93.184.216.34/"):
        await subscribe(client, org, owner, url, ["order.paid"])


@db
async def test_delivery_time_rebinding_pinning_and_proxy_bypass(shop, dns, monkeypatch, receiver):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner)
    connected = []
    real_connect = httpcore.AnyIOBackend.connect_tcp

    async def recording(self, host, port, *args, **kwargs):
        connected.append((host, port))
        if not ipaddress.ip_address(host).is_loopback:
            raise httpcore.ConnectError("Test never contacts non-loopback addresses.")
        return await real_connect(self, host, port, *args, **kwargs)

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", recording)
    # Ambient proxy configuration must be ignored.
    async with Receiver() as proxy, Receiver(host="127.0.0.2") as decoy:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.port}")
        monkeypatch.delenv("NO_PROXY", raising=False)
        # DNS rebinding: public at registration, loopback at delivery.
        dns["rebind.example"] = ["93.184.216.34"]
        rebind, _ = await subscribe(client, org, owner, f"http://rebind.example:{receiver.port}/x", ["order.paid"])
        dns["rebind.example"] = ["127.0.0.1"]
        # Public destination: the connection goes to exactly the validated address.
        dns["public.example"] = ["93.184.216.34"]
        public, _ = await subscribe(client, org, owner, "https://public.example/x", ["order.paid"])
        # Pinning: the resolver validates 127.0.0.1 (allowlisted host). If the client resolved the
        # name itself, the system resolver below would send it to the decoy on 127.0.0.2.
        real_getaddrinfo = socket.getaddrinfo

        def system_resolver(host, *args, **kwargs):
            if host == "pinned.test":
                return real_getaddrinfo("127.0.0.2", *args, **kwargs)
            return real_getaddrinfo(host, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", system_resolver)
        pinned, secret = await subscribe(client, org, owner, f"http://pinned.test:{receiver.port}/pinned", ["order.paid"])
        decoy_port_hook, _ = await subscribe(client, org, owner, f"http://pinned.test:{decoy.port}/pinned", ["order.paid"])
        await paid_order(client, event, await register(client), ticket)
        await settled(pool, pinned)
        await finished_attempts(pool, rebind, public, decoy_port_hook)
        assert (await attempts_of(pool, rebind))[0][1:4] == (None, "failed", "forbidden_destination")
        assert (await attempts_of(pool, public))[0][1:4] == (None, "failed", "connection_error")
        assert ("93.184.216.34", 443) in connected
        assert all(ipaddress.ip_address(host) for host, _ in connected)  # Only IP literals reach the socket layer.
        ((request,),) = [[r for r in receiver.requests if r.target == "/pinned"]]
        assert request.peer == "127.0.0.1" and request.headers["host"] == f"pinned.test:{receiver.port}"
        verify(request, secret)
        assert not any(r.target == "/x" for r in receiver.requests)
        assert proxy.requests == [] and decoy.requests == []
        # The decoy-port subscription also pinned to 127.0.0.1 and therefore found nothing listening there.
        assert (await attempts_of(pool, decoy_port_hook))[0][1:4] == (None, "failed", "connection_error")


@db
async def test_https_keeps_certificate_and_hostname_verification(shop, dns, monkeypatch, tmp_path):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner)
    authority = LocalCA(tmp_path)
    async with Receiver(tls=authority.server_context("secure.test")) as secure:
        good, secret = await subscribe(client, org, owner, f"https://secure.test:{secure.port}/tls", ["order.paid"])
        wrong, _ = await subscribe(client, org, owner, f"https://wrong.test:{secure.port}/tls", ["order.paid"])
        # Default trust store: the local CA is unknown, so the first event's deliveries fail TLS.
        await paid_order(client, event, await register(client), ticket)
        await finished_attempts(pool, good, wrong)
        assert (await attempts_of(pool, good))[0][1:4] == (None, "failed", "tls_error")
        for name in ("good", "wrong"):
            hook = good if name == "good" else wrong
            assert (await client.delete(f"{hooks_url(org)}/{hook['id']}", headers=headers(owner))).status_code == 204
        assert secure.requests == []
        # Trusting the local CA: the pinned connection still verifies against the URL hostname.
        monkeypatch.setattr(delivery, "default_ssl_context", authority.client_context)
        good, secret = await subscribe(client, org, owner, f"https://secure.test:{secure.port}/tls", ["order.paid"])
        wrong, _ = await subscribe(client, org, owner, f"https://wrong.test:{secure.port}/tls", ["order.paid"])
        await paid_order(client, event, await register(client), ticket)
        await secure.wait(1)
        await finished_attempts(pool, good, wrong)
        assert len(secure.requests) == 1
        verify(secure.requests[0], secret)
        assert secure.requests[0].headers["host"] == f"secure.test:{secure.port}"
        assert "secure.test" in secure.sni and "wrong.test" in secure.sni
        assert (await attempts_of(pool, good))[0][1:4] == (204, "succeeded", None)
        assert (await attempts_of(pool, wrong))[0][1:4] == (None, "failed", "tls_error")
        assert (await client.delete(f"{hooks_url(org)}/{wrong['id']}", headers=headers(owner))).status_code == 204


# ---- E. Concurrency and transactional correctness ----

async def wait_for_lock_waiters(pool, count, like="%"):
    async with asyncio.timeout(10):
        while True:
            ((waiters,),) = await query(pool, """
                SELECT count(*) FROM pg_stat_activity
                WHERE application_name IN ('gatehouse', 'gatehouse-test') AND wait_event_type = 'Lock'
                  AND query LIKE %s
            """, (like,))
            if waiters >= count:
                return
            await asyncio.sleep(0.01)


@asynccontextmanager
async def held(pool, statement, args=()):
    """Hold a lock in a separate transaction until the block exits."""
    async with pool.connection() as connection:
        await connection.execute("BEGIN")
        try:
            await connection.execute(statement, args)
            yield
        finally:
            await connection.execute("COMMIT")


async def deliveries_for(pool, webhook, order_id):
    rows = await query(pool, """
        SELECT count(*) FROM webhook_deliveries d JOIN outbox o ON o.id = d.outbox_id
        WHERE d.subscription_id = %s AND o.payload->>'order_id' = %s
    """, (webhook["id"], order_id))
    return rows[0][0]


@db
async def test_concurrent_payment_check_in_and_refund_produce_single_logical_deliveries(pause_webhooks, world):
    client, pool, org, owner, users = world.client, world.pool, world.org, world.owner, world.users
    owner_hook, _ = await subscribe(client, org, owner, "http://receiver.test:9/x")
    lead_hook, _ = await subscribe(client, org, users["music_lead"], "http://receiver.test:9/x")
    event, ticket = world.events["M"], world.tickets["M"]
    buyer = users["buyer"]
    order = created(await create(client, event, buyer, line(ticket, 2)))["order"]
    async with pool.connection() as guard:
        await guard.execute("BEGIN")
        await lock_event_for_write(guard, org["id"], event["id"])
        tasks = [asyncio.create_task(pay(client, order, buyer)) for _ in range(12)]
        await wait_for_lock_waiters(pool, 6)
        await guard.execute("COMMIT")
    responses = await asyncio.gather(*tasks)
    assert sorted(r.status_code for r in responses) == [200] + [409] * 11
    paid = next(r.json() for r in responses if r.status_code == 200)
    assert await deliveries_for(pool, owner_hook, order["id"]) == 1
    assert await deliveries_for(pool, lead_hook, order["id"]) == 1

    code = paid["tickets"][0]["code"]
    async with pool.connection() as guard:
        await guard.execute("BEGIN")
        await guard.execute("SELECT id FROM organizations WHERE id = %s FOR UPDATE", (org["id"],))
        tasks = [asyncio.create_task(scan(client, world.path("M"), owner, code)) for _ in range(12)]
        await wait_for_lock_waiters(pool, 6)
        await guard.execute("COMMIT")
    responses = await asyncio.gather(*tasks)
    assert sorted(r.status_code for r in responses) == [200] + [409] * 11
    checks = await query(pool, """
        SELECT count(*) FROM webhook_deliveries d JOIN outbox o ON o.id = d.outbox_id
        WHERE o.topic = 'ticket.checked_in' AND o.payload->>'ticket_id' = %s GROUP BY d.subscription_id
    """, (paid["tickets"][0]["id"],))
    assert checks == [(1,), (1,)]

    key = new_id()
    async with pool.connection() as guard:
        await guard.execute("BEGIN")
        await guard.execute("SELECT id FROM organizations WHERE id = %s FOR UPDATE", (org["id"],))
        tasks = [asyncio.create_task(refund(client, org, order, owner, [paid["tickets"][1]["id"]], key=key)) for _ in range(10)]
        await wait_for_lock_waiters(pool, 5)
        await guard.execute("COMMIT")
    responses = await asyncio.gather(*tasks)
    assert {r.status_code for r in responses} == {201} and len({r.content for r in responses}) == 1
    refunds = await query(pool, """
        SELECT d.subscription_id, count(*) FROM webhook_deliveries d JOIN outbox o ON o.id = d.outbox_id
        WHERE o.topic = 'order.refunded' AND o.payload->>'order_id' = %s GROUP BY d.subscription_id
    """, (order["id"],))
    assert sorted(count for _, count in refunds) == [1, 1]
    # Failed business actions leave no logical delivery.
    second = created(await create(client, event, buyer, line(ticket)))["order"]
    assert (await pay(client, second, buyer, DECLINE)).status_code == 402
    assert await deliveries_for(pool, owner_hook, second["id"]) == 0
    assert (await refund(client, org, order, owner, [paid["tickets"][1]["id"]])).status_code == 409
    ((duplicates,),) = await query(pool, """
        SELECT count(*) FROM (SELECT outbox_id, subscription_id FROM webhook_deliveries GROUP BY 1, 2 HAVING count(*) > 1) d
    """)
    assert duplicates == 0
    await reconcile(pool, event)
    await finance_reconcile(pool, org)


async def frozen_at_commit(pool, webhook):
    """Hold a subscription row so a producer's commit-time capture blocks after taking the fence."""
    return held(pool, "SELECT id FROM webhook_subscriptions WHERE id = %s FOR UPDATE", (webhook["id"],))


@db
async def test_subscription_creation_and_deletion_race_event_firing(pause_webhooks, shop):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner)
    anchor, _ = await subscribe(client, org, owner, "http://receiver.test:9/a", ["order.paid"])

    # 1. Creation commits while the payment waits before capture: the new row is captured.
    buyer = await register(client)
    order = created(await create(client, event, buyer, line(ticket)))["order"]
    async with pool.connection() as guard:
        await guard.execute("BEGIN")
        await lock_event_for_write(guard, org["id"], event["id"])
        payment = asyncio.create_task(pay(client, order, buyer))
        await wait_for_lock_waiters(pool, 1)
        early, _ = await subscribe(client, org, owner, "http://receiver.test:9/b", ["order.paid"])
        await guard.execute("COMMIT")
    assert (await payment).status_code == 200
    assert await deliveries_for(pool, early, order["id"]) == 1

    # 2. The payment holds the fence in its commit: creation waits and is not captured.
    buyer = await register(client)
    order = created(await create(client, event, buyer, line(ticket)))["order"]
    async with await frozen_at_commit(pool, anchor):
        payment = asyncio.create_task(pay(client, order, buyer))
        await wait_for_lock_waiters(pool, 1, "COMMIT")
        creation = asyncio.create_task(client.post(hooks_url(org), headers=headers(owner),
                                                   json={"url": "http://receiver.test:9/c", "events": ["order.paid"]}))
        await wait_for_lock_waiters(pool, 2)
        assert not creation.done()
    assert (await payment).status_code == 200
    late = (await creation).json()["webhook"]
    assert await deliveries_for(pool, late, order["id"]) == 0
    assert await deliveries_for(pool, anchor, order["id"]) == 1

    # 3. Deletion committed before capture: not captured. Deletion after capture: cancelled.
    buyer = await register(client)
    order = created(await create(client, event, buyer, line(ticket)))["order"]
    async with pool.connection() as guard:
        await guard.execute("BEGIN")
        await lock_event_for_write(guard, org["id"], event["id"])
        payment = asyncio.create_task(pay(client, order, buyer))
        await wait_for_lock_waiters(pool, 1)
        assert (await client.delete(f"{hooks_url(org)}/{early['id']}", headers=headers(owner))).status_code == 204
        await guard.execute("COMMIT")
    assert (await payment).status_code == 200
    assert await deliveries_for(pool, early, order["id"]) == 0
    buyer = await register(client)
    order = created(await create(client, event, buyer, line(ticket)))["order"]
    async with await frozen_at_commit(pool, anchor):
        payment = asyncio.create_task(pay(client, order, buyer))
        await wait_for_lock_waiters(pool, 1, "COMMIT")
        removal = asyncio.create_task(client.delete(f"{hooks_url(org)}/{late['id']}", headers=headers(owner)))
        await wait_for_lock_waiters(pool, 2)
    assert (await payment).status_code == 200 and (await removal).status_code == 204
    assert await query(pool, """
        SELECT d.status FROM webhook_deliveries d JOIN outbox o ON o.id = d.outbox_id
        WHERE d.subscription_id = %s AND o.payload->>'order_id' = %s
    """, (late["id"], order["id"])) == [("cancelled",)]


@db
async def test_lead_removal_and_reassignment_race_public_payment(pause_webhooks, world):
    client, pool, org, owner, users, teams = world.client, world.pool, world.org, world.owner, world.users, world.teams
    lead = users["music_lead"]
    hook, _ = await subscribe(client, org, lead, "http://receiver.test:9/x", ["order.paid"])
    event, ticket, buyer = world.events["J"], world.tickets["J"], users["buyer"]

    # Payment in its commit holds the fence: the removal waits, so the lead is still eligible.
    order = created(await create(client, event, buyer, line(ticket)))["order"]
    async with await frozen_at_commit(pool, hook):
        payment = asyncio.create_task(pay(client, order, buyer))
        await wait_for_lock_waiters(pool, 1, "COMMIT")
        removal = asyncio.create_task(leave(client, org, owner, teams["M"], lead))
        await wait_for_lock_waiters(pool, 2)
        assert not removal.done()
    assert (await payment).status_code == 200 and (await removal).status_code == 204
    assert await deliveries_for(pool, hook, order["id"]) == 1

    # Removal commits while the payment waits for the event lock: not eligible.
    await joined(client, org, owner, teams["M"], lead, "lead")
    order = created(await create(client, event, buyer, line(ticket)))["order"]
    async with pool.connection() as guard:
        await guard.execute("BEGIN")
        await lock_event_for_write(guard, org["id"], event["id"])
        payment = asyncio.create_task(pay(client, order, buyer))
        await wait_for_lock_waiters(pool, 1)
        assert (await leave(client, org, owner, teams["M"], lead)).status_code == 204
        await guard.execute("COMMIT")
    assert (await payment).status_code == 200
    assert await deliveries_for(pool, hook, order["id"]) == 0

    # Reassignment queued on the event lock before the payment wins; queued after, it loses.
    await joined(client, org, owner, teams["M"], lead, "lead")
    for reassign_first in (True, False):
        destination = teams["V"] if reassign_first else teams["J"]
        order = created(await create(client, event, buyer, line(ticket)))["order"]
        async with pool.connection() as guard:
            await guard.execute("BEGIN")
            await lock_event_for_write(guard, org["id"], event["id"])
            first = asyncio.create_task(client.patch(world.path("J"), headers=headers(owner), json={"team_id": destination["id"]})
                                        if reassign_first else pay(client, order, buyer))
            await wait_for_lock_waiters(pool, 1)
            second = asyncio.create_task(pay(client, order, buyer) if reassign_first else client.patch(
                world.path("J"), headers=headers(owner), json={"team_id": teams["V"]["id"]}))
            await wait_for_lock_waiters(pool, 2)
            await guard.execute("COMMIT")
        assert {(await first).status_code, (await second).status_code} == {200}
        assert await deliveries_for(pool, hook, order["id"]) == (0 if reassign_first else 1)
        response = await client.patch(world.path("J"), headers=headers(owner), json={"team_id": teams["J"]["id"]})
        assert response.status_code == 200


@db
async def test_membership_and_hierarchy_changes_race_expiry_promotion(pause_worker, pause_webhooks, world):
    client, pool, org, owner, users, teams = world.client, world.pool, world.org, world.owner, world.users, world.teams
    lead = users["music_lead"]
    hook, _ = await subscribe(client, org, lead, "http://receiver.test:9/x", ["waitlist.promoted"])
    path, _ = await new_event(client, f"/api/orgs/{org['id']}/events", owner, team_id=teams["J"]["id"])
    ticket = (await new_ticket(client, path, owner, price_cents=500, quantity=1))["id"]
    event = await publish(client, path, owner)

    async def promotion_setup(hold):
        """The sold-out unit is held by `hold`; a new waiter joins and the hold becomes overdue."""
        waiter = await register(client)
        assert (await wait_join(client, event, ticket, waiter)).status_code == 201
        await set_overdue(pool, hold)
        return waiter

    async def promoted_order(waiter):
        ((order_id,),) = await query(pool, """
            SELECT payload->>'order_id' FROM outbox WHERE topic = 'waitlist.promoted' AND payload->>'user_id' = %s
        """, (waiter["user"]["id"],))
        return {"id": order_id}

    async def promoted_for(waiter):
        rows = await query(pool, """
            SELECT count(d.id) FROM outbox o LEFT JOIN webhook_deliveries d ON d.outbox_id = o.id AND d.subscription_id = %s
            WHERE o.topic = 'waitlist.promoted' AND o.payload->>'user_id' = %s GROUP BY o.id
        """, (hook["id"], waiter["user"]["id"]))
        return rows

    # Promotion holds the fence in its commit: removal waits and the lead is captured.
    first_hold = created(await create(client, event, await register(client), line(ticket)))["order"]
    waiter = await promotion_setup(first_hold)
    async with await frozen_at_commit(pool, hook):
        expiry = asyncio.create_task(expire_due_batch(pool))
        await wait_for_lock_waiters(pool, 1, "COMMIT")
        removal = asyncio.create_task(leave(client, org, owner, teams["M"], lead))
        await wait_for_lock_waiters(pool, 2)
        assert not removal.done()
    await expiry
    assert (await removal).status_code == 204
    assert await promoted_for(waiter) == [(1,)]

    # Reparenting J away from M commits while expiry waits for the event lock: not captured.
    await joined(client, org, owner, teams["M"], lead, "lead")
    waiter = await promotion_setup(await promoted_order(waiter))
    async with pool.connection() as guard:
        await guard.execute("BEGIN")
        await lock_event_for_write(guard, org["id"], event["id"])
        expiry = asyncio.create_task(expire_due_batch(pool))
        await wait_for_lock_waiters(pool, 1)
        response = await client.patch(f"/api/orgs/{org['id']}/teams/{teams['J']['id']}", headers=headers(owner),
                                      json={"parent_team_id": teams["S"]["id"]})
        assert response.status_code == 200, response.text
        await guard.execute("COMMIT")
    await expiry
    assert await promoted_for(waiter) == [(0,)]
    await reconcile(pool, event)


@db
async def test_mixed_storm_has_no_deadlocks_errors_or_orphans(pause_webhooks, world):
    client, pool, org, owner, users, teams = world.client, world.pool, world.org, world.owner, world.users, world.teams
    owner_hook, _ = await subscribe(client, org, owner, "http://receiver.test:9/x", ["order.paid"])
    lead_hook, _ = await subscribe(client, org, users["music_lead"], "http://receiver.test:9/x", ["order.paid"])
    buyers = await synthetic_buyers(pool, 40)

    async def purchase(buyer, name):
        response = await create(client, world.events[name], buyer, line(world.tickets[name]))
        if response.status_code != 201:
            return [response]
        order = response.json()["order"]
        return [response, await pay(client, order, buyer)]

    async def churn(i):
        results = []
        if i % 3 == 0:
            results.append(await leave(client, org, owner, teams["M"], users["music"]))
            results.append(await client.post(f"/api/orgs/{org['id']}/teams/{teams['M']['id']}/members", headers=headers(owner),
                                             json={"user_id": users["music"]["user"]["id"], "role": "member"}))
        elif i % 3 == 1:
            parent = teams["S"] if i % 2 else teams["M"]
            results.append(await client.patch(f"/api/orgs/{org['id']}/teams/{teams['J']['id']}", headers=headers(owner),
                                              json={"parent_team_id": parent["id"]}))
        else:
            response = await client.post(hooks_url(org), headers=headers(users["music_lead"]),
                                         json={"url": "http://receiver.test:9/y", "events": ["order.paid"]})
            results.append(response)
            if response.status_code == 201:
                results.append(await client.delete(f"{hooks_url(org)}/{response.json()['webhook']['id']}",
                                                   headers=headers(users["music_lead"])))
        return results

    names = ("M", "J", "S", "none")
    batches = await asyncio.gather(
        *(purchase(buyer, names[i % 4]) for i, buyer in enumerate(buyers)), *(churn(i) for i in range(12)))
    purchases, churned = batches[:len(buyers)], batches[len(buyers):]
    assert all(r.status_code in (200, 201) for batch in purchases for r in batch)
    # Overlapping churn may legitimately see 404 (already removed) or 409 (already a member); never 5xx.
    assert all(r.status_code in (200, 201, 204, 404, 409) for batch in churned for r in batch), [
        (r.status_code, r.text) for batch in churned for r in batch]
    ((paid,),) = await query(pool, "SELECT count(*) FROM outbox WHERE organization_id = %s AND topic = 'order.paid'", (org["id"],))
    assert paid == 40
    # The organization-wide subscription existed throughout, so it has every logical event exactly once.
    assert len(await captured(pool, owner_hook)) == 40
    ((orphans,),) = await query(pool, """
        SELECT count(*) FROM webhook_deliveries d LEFT JOIN outbox o ON o.id = d.outbox_id
        LEFT JOIN webhook_subscriptions s ON s.id = d.subscription_id WHERE o.id IS NULL OR s.id IS NULL
    """)
    assert orphans == 0
    for name in names:
        await reconcile(pool, world.events[name])
    await finance_reconcile(pool, org)


@db
async def test_rollback_and_historical_outbox_rows_create_no_deliveries(shop):
    client, pool, owner, org = shop
    hook, _ = await subscribe(client, org, owner, "http://receiver.test:9/x")
    with pytest.raises(RuntimeError):
        async with transaction(pool) as connection:
            await connection.execute("""
                INSERT INTO outbox (id, organization_id, topic, payload) VALUES (%s, %s, 'order.paid', '{}')
            """, (new_id(), org["id"]))
            raise RuntimeError("roll back")
    assert await captured(pool, hook) == []
    # A row whose topic is not a webhook topic never produces a delivery.
    async with transaction(pool) as connection:
        await connection.execute("INSERT INTO outbox (id, organization_id, topic, payload) VALUES (%s, %s, 'test', '{}')",
                                 (new_id(), org["id"]))
    assert await captured(pool, hook) == []
    # Capture refuses a non-READ COMMITTED producer instead of reading an older snapshot.
    with pytest.raises(Exception, match="READ COMMITTED"):
        async with transaction(pool) as connection:
            await connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            await connection.execute("INSERT INTO outbox (id, organization_id, topic, payload) VALUES (%s, %s, 'order.paid', '{}')",
                                     (new_id(), org["id"]))
    assert await captured(pool, hook) == []


# ---- Restart recovery ----

@db
@pytest.mark.parametrize("delete_before_finish", [False, True])
async def test_claimed_webhook_has_a_terminal_attempt(pause_webhooks, shop, receiver, delete_before_finish):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner)
    webhook, _ = await subscribe(client, org, owner, target(receiver), ["order.paid"])
    await paid_order(client, event, await register(client), ticket)
    ((delivery_id,),) = await query(pool, """
        UPDATE webhook_deliveries SET next_attempt_at = '-infinity' WHERE subscription_id = %s RETURNING id
    """, (webhook["id"],))
    claim, = await claim_due(pool, SecretBox(a08_settings().cursor_key), RETRY_BASE, 1)
    assert claim.delivery_id == delivery_id

    result = delivery.AttemptResult(204, None)
    if delete_before_finish:
        assert (await client.delete(f"{hooks_url(org)}/{webhook['id']}", headers=headers(owner))).status_code == 204
        assert (await attempts_of(pool, webhook))[0][:4] == (1, None, "failed", "interrupted")
        await finish(pool, claim, result, RETRY_BASE)
    else:
        async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
            async with transaction(pool) as connection:
                await connection.execute("SELECT id FROM webhook_deliveries WHERE id = %s FOR UPDATE", (delivery_id,))
                tasks.create_task(finish(pool, claim, result, RETRY_BASE))
                await wait_for_lock_waiters(pool, 1, "%webhook_deliveries%")
                # Completion is still waiting for the delivery and has not locked the attempt.
                await connection.execute("SELECT id FROM webhook_attempts WHERE id = %s FOR UPDATE NOWAIT",
                                         (claim.attempt_id,))

    status, attempt = ("cancelled", (1, None, "failed", "interrupted")) if delete_before_finish else (
        "succeeded", (1, 204, "succeeded", None))
    assert await query(pool, "SELECT status, lease_token FROM webhook_deliveries WHERE id = %s",
                       (delivery_id,)) == [(status, None)]
    assert (await attempts_of(pool, webhook))[0][:4] == attempt


@db
async def test_restart_recovers_queued_scheduled_and_interrupted_deliveries(dns, monkeypatch, receiver):
    settings = a08_settings()
    original = __import__("gatehouse.main", fromlist=["run_webhooks"]).run_webhooks

    async def idle(_worker):
        await asyncio.Event().wait()

    monkeypatch.setattr("gatehouse.main.run_webhooks", idle)
    async with serve(settings) as (client, app):
        pool = app.state.pool
        owner = await register(client)
        org = await create_org(client, owner)
        _, event, ticket = await shop_event(client, org, owner)
        queued, secret = await subscribe(client, org, owner, target(receiver, path="/queued"), ["order.paid"])
        await paid_order(client, event, await register(client), ticket)
        assert await query(pool, "SELECT status, attempts FROM webhook_deliveries WHERE subscription_id = %s",
                           (queued["id"],)) == [("pending", 0)]
    monkeypatch.setattr("gatehouse.main.run_webhooks", original)
    # Restart with a live worker: the queued delivery is sent exactly once.
    replies = {"/queued": iter([(204, "", 0)]), "/retry": iter([(500, "", 0)]), "/stall": iter([(204, "", None)])}
    receiver.behavior = lambda request: next(replies[request.target], (204, "", 0))
    async with serve(settings) as (client, app):
        pool = app.state.pool
        await receiver.wait(1)
        await settled(pool, queued)
        verify(receiver.requests[0], secret)
        retry, _ = await subscribe(client, org, owner, target(receiver, path="/retry"), ["order.paid"])
        stall, _ = await subscribe(client, org, owner, target(receiver, path="/stall"), ["order.paid"])
        await paid_order(client, event, await register(client), ticket)
        async with asyncio.timeout(10):
            while not ((await attempts_of(pool, retry)) and (await attempts_of(pool, retry))[0][2] == "failed"
                       and await attempts_of(pool, stall)):
                await asyncio.sleep(0.02)
    # The first app stopped while /retry was scheduled and /stall was in flight.
    await asyncio.sleep(0.2)
    async with serve(settings) as (client, app):
        pool = app.state.pool
        # Accelerate lease expiry (normally 30 s) for the interrupted attempt.
        await query(pool, "UPDATE webhook_deliveries SET lease_until = clock_timestamp() WHERE subscription_id = %s AND lease_until IS NOT NULL",
                    (stall["id"],))
        await settled(pool, retry)
        await settled(pool, stall)
        assert [row[:4] for row in await attempts_of(pool, retry)] == [(1, 500, "failed", "http_status"), (2, 204, "succeeded", None)]
        assert [row[:4] for row in await attempts_of(pool, stall)] == [(1, None, "failed", "interrupted"), (2, 204, "succeeded", None)]
    bodies = [r.body for r in receiver.requests if r.target == "/retry"]
    assert len(bodies) == 2 and bodies[0] == bodies[1]
    # The queued subscription also received the second order's event: one receipt per logical event.
    queued_ids = [r.json()["id"] for r in receiver.requests if r.target == "/queued"]
    assert len(queued_ids) == 2 and len(set(queued_ids)) == 2


# ---- F. Asynchronous latency and a preliminary workload ----

@db
async def test_business_latency_is_independent_of_receivers(shop, dns, capsys):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner, quantity=500)
    buyers = await synthetic_buyers(pool, 60)
    results = {}
    async with Receiver() as fast, Receiver() as slow:
        slow.behavior = lambda r: (200, "", None)
        scenarios = [("none", None), ("fast", fast), ("stalled", slow)]
        for index, (name, server) in enumerate(scenarios):
            hooks = [(await subscribe(client, org, owner, target(server, "slow.test" if name == "stalled" else "receiver.test"),
                                      ["order.paid"]))[0] for _ in range(3)] if server else []
            timings = []
            for buyer in buyers[index * 20:(index + 1) * 20]:
                order = created(await create(client, event, buyer, line(ticket)))["order"]
                started = time.perf_counter()
                response = await pay(client, order, buyer)
                timings.append(time.perf_counter() - started)
                assert response.status_code == 200
            results[name] = (statistics.median(timings), max(timings))
            for hook in hooks:
                assert (await client.delete(f"{hooks_url(org)}/{hook['id']}", headers=headers(owner))).status_code == 204
    with capsys.disabled():
        print("\nA08 pay latency (median, max) seconds:", {k: (round(a, 4), round(b, 4)) for k, (a, b) in results.items()})
    assert results["stalled"][1] < 1.0 and results["fast"][1] < 1.0
    assert results["stalled"][0] < results["none"][0] + 0.1


@db
async def test_preliminary_fifty_client_workload(world, receiver, capsys):
    client, pool, org, owner, users = world.client, world.pool, world.org, world.owner, world.users
    owner_hook, secret = await subscribe(client, org, owner, target(receiver), ["order.paid", "ticket.checked_in"])
    lead_hook, _ = await subscribe(client, org, users["music_lead"], target(receiver), ["order.paid"])
    buyers = await synthetic_buyers(pool, 50)
    names = ("M", "J", "S", "none", "V")

    async def journey(i, buyer):
        name = names[i % 5]
        response = await create(client, world.events[name], buyer, line(world.tickets[name]))
        if response.status_code != 201:
            return name, [response]
        order = response.json()["order"]
        paid = await pay(client, order, buyer)
        if paid.status_code != 200:
            return name, [response, paid]
        checked = await scan(client, world.path(name), owner, paid.json()["tickets"][0]["code"])
        return name, [response, paid, checked]

    started = time.perf_counter()
    journeys = await asyncio.gather(*(journey(i, b) for i, b in enumerate(buyers)))
    elapsed = time.perf_counter() - started
    statuses = [r.status_code for _, rs in journeys for r in rs]
    sold_out = sum(1 for _, rs in journeys if rs[0].status_code == 409)
    await settled(pool, timeout=60)
    expected_lead = sum(1 for name, rs in journeys if name in ("M", "J") and len(rs) >= 2 and rs[1].status_code == 200)
    with capsys.disabled():
        print(f"\nA08 workload: 50 clients, {len(statuses)} requests in {elapsed:.2f}s, "
              f"statuses {sorted(set(statuses))}, sold_out={sold_out}, receipts={len(receiver.requests)}")
    assert all(status in (200, 201) for status in statuses)
    assert len(await captured(pool, owner_hook)) == 100 and len(await captured(pool, lead_hook)) == expected_lead == 20
    assert len(receiver.requests) == 120
    assert len({(r.json()["id"], r.headers["x-gatehouse-signature"]) for r in receiver.requests}) == 120
    ((failed,),) = await query(pool, """
        SELECT count(*) FROM webhook_deliveries d JOIN webhook_subscriptions s ON s.id = d.subscription_id
        WHERE s.organization_id = %s AND d.status <> 'succeeded'
    """, (org["id"],))
    assert failed == 0
    for name in names:
        await reconcile(pool, world.events[name])
    await finance_reconcile(pool, org)


@db
async def test_undecryptable_secret_does_not_block_other_deliveries(shop, receiver):
    client, pool, owner, org = shop
    _, event, ticket = await shop_event(client, org, owner)
    broken, _ = await subscribe(client, org, owner, target(receiver, path="/broken"), ["order.paid"])
    healthy, secret = await subscribe(client, org, owner, target(receiver, path="/healthy"), ["order.paid"])
    await query(pool, "UPDATE webhook_subscriptions SET secret_ciphertext = %s WHERE id = %s", (b"\0" * 40, broken["id"]))
    await paid_order(client, event, await register(client), ticket)
    await settled(pool, healthy)
    await settled(pool, broken)
    assert [r.target for r in receiver.requests] == ["/healthy"]
    verify(receiver.requests[0], secret)
    assert await query(pool, "SELECT status, attempts FROM webhook_deliveries WHERE subscription_id = %s",
                       (broken["id"],)) == [("failed", 0)]
