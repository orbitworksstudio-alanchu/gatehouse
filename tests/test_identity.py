import asyncio
import hashlib
import os
from datetime import timedelta

import httpx
import pytest

from gatehouse.api import admission
from gatehouse.api.errors import APIError
from gatehouse.db.transactions import transaction
from gatehouse.identity import auth
from gatehouse.identity.auth import lock_login_email
from gatehouse.identity.permissions import (
    OrderAction, OrgAction, require_event_visibility, require_order_access,
    require_org_permission, require_published_event,
)
from gatehouse.ids import new_id
from gatehouse.main import create_app

pytestmark = pytest.mark.anyio
requires_db = pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service.")
PASSWORD = "synthetic-example-password"
JSON_HEADERS = {"Content-Type": "application/json"}


@pytest.fixture
async def identity():
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10) as client:
            yield client, app.state.pool


def email():
    # A fixed letter prefix: a random ID may start with "-", which CSV export correctly escapes.
    return f"u{new_id().lower()}@example.test"


def headers(account):
    return {"Authorization": f"Bearer {account['token']}"}


def assert_error(response, status, code):
    assert response.status_code == status, response.text
    assert set(response.json()) == {"error"}
    assert set(response.json()["error"]) == {"code", "message"}
    assert response.json()["error"]["code"] == code
    assert isinstance(response.json()["error"]["message"], str)
    return response.json()["error"]


def assert_public_user(user):
    assert set(user) == {"id", "name", "email", "created_at"}
    assert len(user["id"]) == 32 and user["created_at"].endswith("Z")


async def register(client, *, address=None, password=PASSWORD):
    response = await client.post("/api/auth/register", json={
        "email": address or email(), "password": password, "name": "Test User",
    })
    assert response.status_code == 201, response.text
    account = response.json()
    assert set(account) == {"user", "token"}
    assert len(account["token"]) == 43
    assert_public_user(account["user"])
    return account


async def create_org(client, actor, *, slug=None):
    response = await client.post("/api/orgs", headers=headers(actor), json={
        "name": "Test Organization", "slug": slug or f"org-{new_id().lower().replace('_', '-')}",
    })
    assert response.status_code == 201, response.text
    org = response.json()["org"]
    assert set(org) == {"id", "name", "slug", "created_at"}
    assert org["created_at"].endswith("Z")
    return org


async def add_member(client, org, actor, target, role="staff"):
    response = await client.post(f"/api/orgs/{org['id']}/members", headers=headers(actor), json={
        "email": target["user"]["email"].upper(), "role": role,
    })
    assert response.status_code == 201, response.text
    assert response.json() == {"user": target["user"], "role": role}


async def query(pool, statement, parameters=()):
    async with pool.connection() as connection:
        return await (await connection.execute(statement, parameters)).fetchall()


async def verified_overlap(pool, hold_lock, requests, *, waiting_for, minimum=2, rollback=False):
    """Hold the real DB barrier until multiple application statements are blocked."""
    async with asyncio.timeout(20):
        async with asyncio.TaskGroup() as tasks:
            async with pool.connection() as guard:
                await guard.execute("BEGIN")
                try:
                    await hold_lock(guard)
                    running = [tasks.create_task(request) for request in requests]
                    async with asyncio.timeout(6):
                        while True:
                            ((waiters,),) = await query(pool, """
                                SELECT count(*) FROM pg_stat_activity
                                WHERE application_name = 'gatehouse' AND wait_event_type = 'Lock'
                                  AND query LIKE %s
                            """, (waiting_for,))
                            if waiters >= minimum:
                                assert sum(not task.done() for task in running) >= minimum
                                break
                            await asyncio.sleep(0.01)
                finally:
                    await guard.execute("ROLLBACK" if rollback else "COMMIT")
        return [task.result() for task in running]


@requires_db
async def test_session_lifecycle_and_password_storage(identity):
    client, pool = identity
    address = email()
    account = await register(client, address=address.upper())
    assert account["user"]["email"] == address
    assert await query(pool, """
        SELECT password_hash LIKE %s
        FROM users WHERE id = %s
    """, ("$argon2id$v=19$m=32768,t=3,p=1$%", account["user"]["id"])) == [(True,)]
    duplicate = await client.post("/api/auth/register", json={
        "email": address, "password": PASSWORD, "name": "Duplicate User",
    })
    assert_error(duplicate, 409, "email_taken")
    logged_in = await client.post("/api/auth/login", json={"email": address.upper(), "password": PASSWORD})
    assert logged_in.status_code == 200
    assert logged_in.headers["cache-control"] == "no-store"
    second = logged_in.json()
    assert second["user"] == account["user"]
    assert_public_user(second["user"])
    assert second["token"] != account["token"]

    digest = hashlib.sha256(account["token"].encode()).digest()
    ((lifetime,),) = await query(pool, """
        SELECT s.expires_at - u.created_at
        FROM sessions s JOIN users u ON s.user_id = u.id WHERE s.token_hash = %s
    """, (digest,))
    assert timedelta(hours=24) <= lifetime < timedelta(hours=24, seconds=5)

    app = create_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as restarted:
            me = await restarted.get("/api/me", headers=headers(account))
            assert me.status_code == 200 and me.json() == {"user": account["user"]}

    invalid_logout = await client.post("/api/auth/logout", headers=headers(account), json={})
    assert_error(invalid_logout, 400, "validation_error")
    logged_out = await client.post("/api/auth/logout", headers=headers(account))
    assert logged_out.status_code == 204 and logged_out.content == b""
    assert_error(await client.get("/api/me", headers=headers(account)), 401, "unauthenticated")
    assert await query(pool, "SELECT 1 FROM sessions WHERE token_hash = %s", (digest,)) == []
    assert (await client.get("/api/me", headers=headers(second))).json() == {"user": second["user"]}

    await query(pool, """
        UPDATE sessions SET expires_at = clock_timestamp() - interval '1 second'
        WHERE token_hash = %s RETURNING user_id
    """, (hashlib.sha256(second["token"].encode()).digest(),))
    assert_error(await client.get("/api/me", headers=headers(second)), 401, "unauthenticated")
    for authorization in ("Bearer", "Basic not-a-token", "Bearer bad!", "Bearer " + "x" * 43):
        assert_error(await client.get("/api/me", headers={"Authorization": authorization}), 401, "unauthenticated")
    assert_error(await client.get("/api/me"), 401, "unauthenticated")


@requires_db
@pytest.mark.parametrize("length,status", [(9, 400), (10, 201), (1024, 201), (1025, 400)])
async def test_registration_password_character_limits(identity, length, status):
    client, _ = identity
    password = "🌿" * length
    address = email()
    response = await client.post("/api/auth/register", json={
        "email": address, "password": password, "name": "Boundary User",
    })
    if status == 400:
        assert_error(response, 400, "validation_error")
    else:
        assert response.status_code == status
        assert_public_user(response.json()["user"])
        assert (await client.post("/api/auth/login", json={"email": address, "password": password})).status_code == 200


@requires_db
async def test_concurrent_duplicate_registration(identity):
    client, pool = identity
    address = email()

    async def guard(connection):
        await connection.execute("""
            INSERT INTO users (id, email, name, password_hash) VALUES (%s, %s, 'sentinel', 'unused')
        """, (new_id(), address))

    responses = await verified_overlap(pool, guard, [
        client.post("/api/auth/register", json={"email": variant, "password": PASSWORD, "name": "Concurrent User"})
        for variant in (address, address.upper())
    ], waiting_for="%INSERT INTO users%", rollback=True)
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert_error(next(response for response in responses if response.status_code == 409), 409, "email_taken")
    assert await query(pool, """
        SELECT count(*) FROM users u JOIN sessions s ON s.user_id = u.id WHERE u.email = %s
    """, (address,)) == [(1,)]


@requires_db
async def test_login_failure_parity_and_rolling_window(identity):
    client, pool = identity
    address = email()
    await register(client, address=address)

    async def attempt(candidate, password):
        return await client.post("/api/auth/login", json={"email": candidate, "password": password})

    wrong = assert_error(await attempt(address, "wrong"), 401, "unauthenticated")
    absent = assert_error(await attempt(email(), "wrong"), 401, "unauthenticated")
    assert wrong == absent
    for _ in range(9):
        assert_error(await attempt(address.upper(), "wrong"), 401, "unauthenticated")
    # A success within the window does not remove failures.
    assert (await attempt(address, PASSWORD)).status_code == 200
    assert_error(await attempt(address, "wrong"), 429, "rate_limited")
    assert_error(await attempt(address.upper(), PASSWORD), 429, "rate_limited")
    assert await query(pool, "SELECT count(*) FROM login_failures WHERE email = %s", (address,)) == [(11,)]
    await query(pool, """
        UPDATE login_failures SET failed_at = clock_timestamp() - interval '61 seconds'
        WHERE id = (SELECT min(id) FROM login_failures WHERE email = %s) RETURNING id
    """, (address,))
    assert (await attempt(address, PASSWORD)).status_code == 200
    assert_error(await attempt(address, "wrong"), 429, "rate_limited")
    assert await query(pool, "SELECT count(*) FROM login_failures WHERE email = %s", (address,)) == [(11,)]


@requires_db
async def test_concurrent_failed_logins_remain_persisted(identity):
    client, pool = identity
    address = email()
    await register(client, address=address)
    async def guard(connection):
        await lock_login_email(connection, address)

    responses = await verified_overlap(pool, guard, [
        client.post("/api/auth/login", json={"email": address if i % 2 else address.upper(), "password": "wrong"})
        for i in range(14)
    ], waiting_for="SELECT pg_advisory_xact_lock(%", minimum=3)
    statuses = [response.status_code for response in responses]
    assert statuses.count(401) == 10 and statuses.count(429) == 4
    assert await query(pool, "SELECT count(*) FROM login_failures WHERE email = %s", (address,)) == [(11,)]
    app = create_app()
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as restarted:
            response = await restarted.post("/api/auth/login", json={"email": address, "password": PASSWORD})
            assert_error(response, 429, "rate_limited")


@requires_db
async def test_org_membership_workflow_and_visibility(identity):
    client, pool = identity
    owner = await register(client)
    staff = await register(client)
    outsider = await register(client)
    org = await create_org(client, owner)
    path = f"/api/orgs/{org['id']}"
    memberships = f"{path}/members"
    owner_target = f"{memberships}/{owner['user']['id']}"
    assert await query(pool, "SELECT user_id, role FROM memberships WHERE organization_id = %s", (org["id"],)) == [
        (owner["user"]["id"], "owner"),
    ]
    assert (await client.get(path, headers=headers(owner))).json() == {"org": org}
    assert (await client.get("/api/orgs", headers=headers(owner))).json() == {
        "items": [{**org, "role": "owner"}], "next_cursor": None,
    }
    assert_error(await client.post(memberships, headers=headers(owner), json={
        "email": email(), "role": "staff",
    }), 404, "not_found")
    assert_error(await client.patch(owner_target, headers=headers(owner), json={"role": "staff"}), 409, "last_owner")
    assert_error(await client.delete(owner_target, headers=headers(owner)), 409, "last_owner")

    await add_member(client, org, owner, staff)
    duplicate = await client.post(memberships, headers=headers(owner), json={
        "email": staff["user"]["email"], "role": "owner",
    })
    assert_error(duplicate, 409, "already_member")
    members = await client.get(memberships, headers=headers(staff))
    assert members.status_code == 200
    assert members.json() == {"items": [
        {"user": owner["user"], "role": "owner"}, {"user": staff["user"], "role": "staff"},
    ], "next_cursor": None}
    assert (await client.get("/api/orgs", headers=headers(staff))).json()["items"] == [{**org, "role": "staff"}]
    assert_error(await client.post(memberships, headers=headers(staff), json={
        "email": outsider["user"]["email"], "role": "staff",
    }), 403, "forbidden")
    for route in (path, memberships):
        assert_error(await client.get(route, headers=headers(outsider)), 404, "not_found")
    staff_target = f"{memberships}/{staff['user']['id']}"
    changed = await client.patch(staff_target, headers=headers(owner), json={"role": "owner"})
    assert changed.status_code == 200
    assert changed.json() == {"user": staff["user"], "role": "owner"}
    removed = await client.delete(staff_target, headers=headers(owner))
    assert removed.status_code == 204 and removed.content == b""
    assert_error(await client.get(path, headers=headers(staff)), 404, "not_found")
    assert_error(await client.patch(staff_target, headers=headers(owner), json={"role": "staff"}), 404, "not_found")
    assert_error(await client.delete(staff_target, headers=headers(owner)), 404, "not_found")


@requires_db
@pytest.mark.parametrize("slug", ["UPPERCASE", "no_underscores", "ab", "a" * 41, "white space", "abc\n"])
async def test_slug_validation(identity, slug):
    client, _ = identity
    owner = await register(client)
    assert_error(await client.post("/api/orgs", headers=headers(owner), json={
        "name": "Test Organization", "slug": slug,
    }), 400, "validation_error")


@requires_db
async def test_slug_boundaries_and_duplicate(identity):
    client, _ = identity
    owner = await register(client)
    source = new_id().lower().replace("_", "-")
    for slug in (source[:3], source + "abcdefgh"):
        await create_org(client, owner, slug=slug)
        assert_error(await client.post("/api/orgs", headers=headers(owner), json={
            "name": "Second Organization", "slug": slug,
        }), 409, "slug_taken")


@requires_db
async def test_concurrent_duplicate_organization_creation(identity):
    client, pool = identity
    first, second = await register(client), await register(client)
    slug = "race-" + new_id().lower().replace("_", "-")

    async def guard(connection):
        await connection.execute("INSERT INTO organizations (id, name, slug) VALUES (%s, 'sentinel', %s)", (new_id(), slug))

    responses = await verified_overlap(pool, guard, [
        client.post("/api/orgs", headers=headers(account), json={"name": "Concurrent Org", "slug": slug})
        for account in (first, second)
    ], waiting_for="%INSERT INTO organizations%", rollback=True)
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert_error(next(response for response in responses if response.status_code == 409), 409, "slug_taken")
    winner = next(account for account, response in zip((first, second), responses) if response.status_code == 201)
    assert await query(pool, """
        SELECT m.user_id, m.role FROM organizations o JOIN memberships m ON o.id = m.organization_id
        WHERE o.slug = %s
    """, (slug,)) == [(winner["user"]["id"], "owner")]


def org_guard(org):
    async def guard(connection):
        await connection.execute("SELECT id FROM organizations WHERE id = %s FOR UPDATE", (org["id"],))

    return guard


ORG_LOCK_QUERY = "SELECT id FROM organizations WHERE id = % FOR UPDATE"


@requires_db
async def test_concurrent_duplicate_member_creation(identity):
    client, pool = identity
    owner, target = await register(client), await register(client)
    org = await create_org(client, owner)
    responses = await verified_overlap(pool, org_guard(org), [
        client.post(f"/api/orgs/{org['id']}/members", headers=headers(owner), json={
            "email": target["user"]["email"], "role": role,
        }) for role in ("staff", "owner")
    ], waiting_for=ORG_LOCK_QUERY)
    assert sorted(response.status_code for response in responses) == [201, 409]
    assert_error(next(response for response in responses if response.status_code == 409), 409, "already_member")
    winner = next(response.json() for response in responses if response.status_code == 201)
    assert await query(pool, "SELECT role FROM memberships WHERE organization_id = %s AND user_id = %s", (
        org["id"], target["user"]["id"],
    )) == [(winner["role"],)]


@requires_db
@pytest.mark.parametrize("race", ["mutual_demotion", "mutual_delete_demote", "self_delete_demote"])
async def test_concurrent_owner_mutations(identity, race):
    client, pool = identity
    first, second = await register(client), await register(client)
    org = await create_org(client, first)
    await add_member(client, org, first, second, "owner")
    first_id, second_id = first["user"]["id"], second["user"]["id"]
    base = f"/api/orgs/{org['id']}/members"

    if race == "mutual_demotion":
        requests = [
            client.patch(f"{base}/{second_id}", headers=headers(first), json={"role": "staff"}),
            client.patch(f"{base}/{first_id}", headers=headers(second), json={"role": "staff"}),
        ]
        valid_results = {(200, 403)}
    elif race == "mutual_delete_demote":
        requests = [
            client.delete(f"{base}/{second_id}", headers=headers(first)),
            client.patch(f"{base}/{first_id}", headers=headers(second), json={"role": "staff"}),
        ]
        valid_results = {(204, 404), (200, 403)}
    else:
        requests = [
            client.delete(f"{base}/{first_id}", headers=headers(first)),
            client.patch(f"{base}/{second_id}", headers=headers(second), json={"role": "staff"}),
        ]
        valid_results = {(204, 409), (200, 409)}

    responses = await verified_overlap(pool, org_guard(org), requests, waiting_for=ORG_LOCK_QUERY)
    assert tuple(sorted(response.status_code for response in responses)) in valid_results
    roles = dict(await query(pool, "SELECT user_id, role FROM memberships WHERE organization_id = %s", (org["id"],)))
    for response in responses:
        if response.status_code >= 400:
            assert_error(response, response.status_code, {403: "forbidden", 404: "not_found", 409: "last_owner"}[response.status_code])
    assert list(roles.values()).count("owner") == 1
    if responses[0].status_code == 200:
        assert roles == {first_id: "owner", second_id: "staff"}
    elif responses[0].status_code == 204:
        deleted = first_id if race == "self_delete_demote" else second_id
        kept = second_id if deleted == first_id else first_id
        assert roles == {kept: "owner"}
    elif race == "self_delete_demote":
        assert roles == {first_id: "owner", second_id: "staff"}
    else:
        assert roles == {first_id: "staff", second_id: "owner"}


@requires_db
async def test_error_precedence_and_malformed_inputs(identity):
    client, _ = identity
    owner, staff, outsider = await register(client), await register(client), await register(client)
    org = await create_org(client, owner)
    await add_member(client, org, owner, staff)
    members = f"/api/orgs/{org['id']}/members"
    existing = f"{members}/{staff['user']['id']}"
    absent = f"{members}/{outsider['user']['id']}"
    broken = {"content": b"{", "headers": JSON_HEADERS}
    assert_error(await client.post("/api/orgs", **broken), 401, "unauthenticated")
    assert_error(await client.patch(existing, **broken), 401, "unauthenticated")

    async def invalid(actor, method, path, status, code):
        request_headers = JSON_HEADERS | headers(actor)
        assert_error(await client.request(method, path, content=b"{", headers=request_headers), status, code)

    for method, path in (("POST", members), ("PATCH", existing), ("DELETE", existing)):
        await invalid(outsider, method, path, 404, "not_found")
        await invalid(staff, method, path, 403, "forbidden")
        await invalid(owner, method, path, 400, "validation_error")
    for method in ("PATCH", "DELETE"):
        await invalid(owner, method, absent, 404, "not_found")
        await invalid(staff, method, absent, 404, "not_found")
        await invalid(owner, method, f"{members}/%00", 404, "not_found")
    assert_error(await client.get("/api/orgs/%00", headers=headers(owner)), 404, "not_found")
    assert_error(await client.post(members, headers=headers(owner), json={
        "email": outsider["user"]["email"].replace("@", "-absent@"), "role": "attendee",
    }), 404, "not_found")
    assert_error(await client.post(members, headers=headers(owner), json={
        "email": staff["user"]["email"], "role": "attendee",
    }), 400, "validation_error")
    assert_error(await client.patch(f"{members}/{owner['user']['id']}", headers=headers(owner), json={
        "role": {"owner": True},
    }), 400, "validation_error")
    for payload in (
        {"email": "missing.domain", "password": PASSWORD, "name": "User"},
        {"email": "first..last@example.test", "password": PASSWORD, "name": "User"},
        {"email": "name@-invalid.test", "password": PASSWORD, "name": "User"},
        {"email": [], "password": PASSWORD, "name": "User"},
        {"email": email(), "password": PASSWORD},
        {"email": email(), "password": PASSWORD, "name": "User", "password_hash": "injected"},
        {"email": email(), "password": PASSWORD, "name": "User", "role": "owner"},
        {"email": email(), "password": PASSWORD, "name": " "},
        {"email": email(), "password": PASSWORD, "name": "x" * 201},
    ):
        assert_error(await client.post("/api/auth/register", json=payload), 400, "validation_error")
    for raw in (b"{", b"[]", b'{"email": "x", "email": "y"}', b'"\\ud800"', b'"\\u0000"', b"\xff"):
        assert_error(await client.post("/api/auth/register", headers=JSON_HEADERS, content=raw), 400, "validation_error")
    assert_error(await client.post("/api/auth/register", headers=JSON_HEADERS, content=b" " * 16385),
                 413, "payload_too_large")
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert_error(await client.get(path), 404, "not_found")


@requires_db
async def test_bound_keyset_pagination(identity):
    client, pool = identity
    owner, staff, outsider = await register(client), await register(client), await register(client)
    org, other = await create_org(client, owner), await create_org(client, owner)
    await add_member(client, org, owner, staff)
    await add_member(client, other, owner, staff)
    user_ids = sorted(new_id() for _ in range(105))
    org_ids = sorted(new_id() for _ in range(105))
    slugs = [f"p-{item.lower().replace('_', '-')}" for item in org_ids]
    async with transaction(pool) as connection:
        await connection.execute("""
            INSERT INTO users (id, email, name, password_hash)
            SELECT ids.id, ids.email, 'Pagination Fixture', 'unused'
            FROM unnest(%s::text[], %s::text[]) AS ids(id, email)
        """, (user_ids, [email() for _ in user_ids]))
        await connection.execute("""
            INSERT INTO memberships (organization_id, user_id, role, created_at)
            SELECT %s, id, 'staff', statement_timestamp() FROM unnest(%s::text[]) AS id
        """, (org["id"], user_ids))
        await connection.execute("""
            INSERT INTO organizations (id, name, slug, created_at)
            SELECT ids.id, 'Pagination Fixture', ids.slug, statement_timestamp()
            FROM unnest(%s::text[], %s::text[]) AS ids(id, slug)
        """, (org_ids, slugs))
        await connection.execute("""
            INSERT INTO memberships (organization_id, user_id, role)
            SELECT id, %s, 'owner' FROM unnest(%s::text[]) AS id
        """, (owner["user"]["id"], org_ids))

    members = f"/api/orgs/{org['id']}/members"
    for path, expected, key in (
        ("/api/orgs", [org["id"], other["id"], *org_ids], lambda item: item["id"]),
        (members, [owner["user"]["id"], staff["user"]["id"], *user_ids], lambda item: item["user"]["id"]),
    ):
        async def page(params=None):
            response = await client.get(path, headers=headers(owner), params=params)
            assert response.status_code == 200, response.text
            return response.json()

        default = await page()
        assert [key(item) for item in default["items"]] == expected[:50]
        capped = await page({"limit": 101})
        assert [key(item) for item in capped["items"]] == expected[:100]
        end = await page({"cursor": capped["next_cursor"], "limit": 100})
        assert [key(item) for item in end["items"]] == expected[100:]
        assert end["next_cursor"] is None
        first = await page({"limit": 1})
        assert [key(item) for item in first["items"]] == expected[:1]
        for bad_limit in ("0", "-1", "true", "1.0"):
            bad = await client.get(path, headers=headers(owner), params={"limit": bad_limit})
            assert_error(bad, 400, "validation_error")
        cursor = default["next_cursor"]
        tampered = ("A" if cursor[0] != "A" else "B") + cursor[1:]
        forged = await client.get(path, headers=headers(owner), params={"cursor": tampered})
        assert_error(forged, 400, "validation_error")
        cross_actor = await client.get(path, headers=headers(staff), params={"cursor": cursor})
        assert_error(cross_actor, 400, "validation_error")
        if path == members:
            cross_org = await client.get(f"/api/orgs/{other['id']}/members", headers=headers(owner), params={"cursor": cursor})
            assert_error(cross_org, 400, "validation_error")
            absent = await client.get(path, headers=headers(outsider), params={"cursor": cursor, "limit": 0})
            assert_error(absent, 404, "not_found")
            wrong_kind = await client.get("/api/orgs", headers=headers(owner), params={"cursor": cursor})
            assert_error(wrong_kind, 400, "validation_error")

    assert (await client.get("/api/orgs", headers=headers(outsider))).json() == {"items": [], "next_cursor": None}


async def test_shared_permissions():
    owner_only = {
        OrgAction.MANAGE_MEMBERS, OrgAction.MANAGE_WEBHOOKS, OrgAction.CANCEL_EVENTS,
        OrgAction.REFUND, OrgAction.VIEW_LEDGER,
    }
    for action in OrgAction:
        require_org_permission("owner", action)
        if action in owner_only:
            with pytest.raises(APIError) as denial:
                require_org_permission("staff", action)
            assert denial.value.status == 403
        else:
            require_org_permission("staff", action)
        with pytest.raises(APIError) as invisible:
            require_org_permission(None, action)
        assert invisible.value.status == 404

    require_event_visibility(None, published=True)
    require_event_visibility("staff", published=False)
    require_published_event(published=True)
    with pytest.raises(APIError) as unpublished:
        require_published_event(published=False)
    assert unpublished.value.status == 404
    with pytest.raises(APIError) as private_event:
        require_event_visibility(None, published=False)
    assert private_event.value.status == 404

    for action in OrderAction:
        require_order_access(actor_id="buyer", buyer_id="buyer", tenant_role=None, action=action)
        for role in ("owner", "staff"):
            if action == OrderAction.VIEW:
                require_order_access(actor_id="member", buyer_id="buyer", tenant_role=role, action=action)
            else:
                with pytest.raises(APIError) as denial:
                    require_order_access(actor_id="member", buyer_id="buyer", tenant_role=role, action=action)
                assert denial.value.status == 403
        with pytest.raises(APIError) as invisible:
            require_order_access(actor_id="outsider", buyer_id="buyer", tenant_role=None, action=action)
        assert invisible.value.status == 404


@pytest.fixture
async def auth_app():
    app = create_app()
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=30) as client:
            yield app, client, app.state.pool


def assert_password_capacity_free(app):
    work = app.state.passwords
    assert work._admissions.available_tokens == auth.PASSWORD_ADMISSIONS
    assert work._admissions.statistics().tasks_waiting == 0
    assert work.login_slots.available_tokens == 8


@requires_db
async def test_fifty_concurrent_registrations_and_logins_queue_instead_of_rejecting(auth_app):
    # A12 found 18 of 50 concurrent registrations and logins rejected with 503 (fail-fast admission).
    app, client, pool = auth_app
    addresses = [email() for _ in range(50)]
    async with asyncio.timeout(60):
        registered = await asyncio.gather(*(client.post("/api/auth/register", json={
            "email": address, "password": PASSWORD, "name": "Concurrent User",
        }) for address in addresses))
    assert [response.status_code for response in registered] == [201] * 50, [r.text for r in registered]
    assert len({response.json()["token"] for response in registered}) == 50
    assert await query(pool, """
        SELECT count(DISTINCT u.id), count(s.token_hash) FROM users u JOIN sessions s ON s.user_id = u.id
        WHERE u.email = ANY(%s)
    """, (addresses,)) == [(50, 50)]
    assert_password_capacity_free(app)

    async with asyncio.timeout(60):
        logged_in = await asyncio.gather(*(client.post("/api/auth/login", json={
            "email": address.upper(), "password": PASSWORD,
        }) for address in addresses))
    assert [response.status_code for response in logged_in] == [200] * 50, [r.text for r in logged_in]
    assert [response.json()["user"]["email"] for response in logged_in] == addresses
    tokens = [response.json()["token"] for response in logged_in]
    for token in tokens[:3]:
        me = await client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
        assert me.status_code == 200, me.text
    assert await query(pool, """
        SELECT count(s.token_hash) FROM users u JOIN sessions s ON s.user_id = u.id WHERE u.email = ANY(%s)
    """, (addresses,)) == [(100,)]
    assert await query(pool, "SELECT count(*) FROM login_failures WHERE email = ANY(%s)", (addresses,)) == [(0,)]
    assert_password_capacity_free(app)


@requires_db
async def test_concurrent_conflicts_and_failed_logins_keep_contract_and_release_capacity(auth_app):
    app, client, pool = auth_app
    taken = email()
    async with asyncio.timeout(60):
        duplicates = await asyncio.gather(*(client.post("/api/auth/register", json={
            "email": taken if i % 2 else taken.upper(), "password": PASSWORD, "name": "Duplicate",
        }) for i in range(12)))
    assert sorted(response.status_code for response in duplicates) == [201] + [409] * 11
    for response in duplicates:
        if response.status_code == 409:
            assert_error(response, 409, "email_taken")
    assert await query(pool, """
        SELECT count(*) FROM users u JOIN sessions s ON s.user_id = u.id WHERE u.email = %s
    """, (taken,)) == [(1,)]
    assert_password_capacity_free(app)

    async with asyncio.timeout(60):
        failed = await asyncio.gather(*(client.post("/api/auth/login", json={
            "email": taken, "password": "wrong-password",
        }) for _ in range(15)))
    statuses = sorted(response.status_code for response in failed)
    assert statuses == [401] * 10 + [429] * 5
    for response in failed:
        assert_error(response, response.status_code, "unauthenticated" if response.status_code == 401 else "rate_limited")
    assert_error(await client.post("/api/auth/login", json={"email": taken, "password": PASSWORD}), 429, "rate_limited")
    assert await query(pool, "SELECT count(*) FROM login_failures WHERE email = %s", (taken,)) == [(11,)]
    assert_password_capacity_free(app)


@requires_db
async def test_password_admission_is_bounded_and_released(auth_app, monkeypatch):
    app, client, pool = auth_app
    work = app.state.passwords
    admissions = work._admissions
    holders = [object() for _ in range(auth.PASSWORD_ADMISSIONS)]
    for holder in holders:
        admissions.acquire_on_behalf_of_nowait(holder)
    try:
        # A full queue rejects at once; a queued request gives up after the wait limit.
        monkeypatch.setattr(auth, "PASSWORD_WAITING", 0)
        address = email()
        payload = {"email": address, "password": PASSWORD, "name": "Queued"}
        assert_error(await client.post("/api/auth/register", json=payload), 503, "service_unavailable")
        monkeypatch.setattr(auth, "PASSWORD_WAITING", 256)
        monkeypatch.setattr(admission, "WAIT_SECONDS", 0.2)
        assert_error(await client.post("/api/auth/register", json=payload), 503, "service_unavailable")
        assert admissions.statistics().tasks_waiting == 0
        assert admissions.available_tokens == 0
        # A queued request proceeds as soon as a slot frees.
        monkeypatch.setattr(admission, "WAIT_SECONDS", 10)
        queued = asyncio.create_task(client.post("/api/auth/register", json=payload))
        async with asyncio.timeout(5):
            while admissions.statistics().tasks_waiting < 1:
                await asyncio.sleep(0.01)
        admissions.release_on_behalf_of(holders.pop())
        assert (await queued).status_code == 201
    finally:
        for holder in holders:
            admissions.release_on_behalf_of(holder)
    assert await query(pool, "SELECT count(*) FROM users WHERE email = %s", (address,)) == [(1,)]

    # A failure inside admitted work (here the hash itself) still returns the slot.
    async def broken_hash(_password):
        raise RuntimeError("synthetic hashing failure")

    monkeypatch.setattr(work, "hash", broken_hash)
    with pytest.raises(RuntimeError):
        await auth.register(pool, work, auth.RegisterInput(email=email(), password=PASSWORD, name="Broken"))
    assert_password_capacity_free(app)
