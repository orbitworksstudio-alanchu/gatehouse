"""A07 Addendum A: nested teams and hierarchical authorization over TCP and PostgreSQL."""

import asyncio
import os
from dataclasses import dataclass

import pytest

from gatehouse.orders import routes as order_routes
from test_attendees import attendees, csv_file, image_bytes, scan, upload_cover, upload_csv
from test_events import new_event, new_ticket, publish
from test_finance import bought, finance_reconcile, ledger, refund
from test_identity import ORG_LOCK_QUERY, add_member, assert_error, create_org, headers, org_guard, register, verified_overlap
from test_orders import create, created, line, order_path, pay, query, shop, tcp  # noqa: F401

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.database,
    pytest.mark.skipif(os.environ.get("GATEHOUSE_DB_TESTS") != "1", reason="Use the Compose test service."),
]


def teams_url(org):
    return f"/api/orgs/{org['id']}/teams"


def members_url(org, team):
    return f"{teams_url(org)}/{team['id']}/members"


async def make_team(client, org, actor, name="Team", parent=None):
    body = {"name": name} if parent is None else {"name": name, "parent_team_id": parent["id"]}
    response = await client.post(teams_url(org), headers=headers(actor), json=body)
    assert response.status_code == 201, response.text
    team = response.json()["team"]
    assert team["name"] == name and team["parent_team_id"] == (parent["id"] if parent else None)
    return team


async def join(client, org, actor, team, user, role="member"):
    return await client.post(members_url(org, team), headers=headers(actor),
                             json={"user_id": user["user"]["id"], "role": role})


async def joined(client, org, actor, team, user, role="member"):
    response = await join(client, org, actor, team, user, role)
    assert response.status_code == 201, response.text
    assert response.json() == {"team_id": team["id"], "user": user["user"], "role": role}


async def leave(client, org, actor, team, user):
    return await client.delete(f"{members_url(org, team)}/{user['user']['id']}", headers=headers(actor))


async def staff_member(client, org, owner):
    account = await register(client)
    await add_member(client, org, owner, account)
    return account


async def pages(client, url, actor, **params):
    items, cursor = [], None
    while True:
        response = await client.get(url, headers=headers(actor), params={**params, **({"cursor": cursor} if cursor else {})})
        assert response.status_code == 200, response.text
        body = response.json()
        items.extend(body["items"])
        if not (cursor := body["next_cursor"]):
            return items


@dataclass
class World:
    client: object
    pool: object
    org: dict
    owner: dict
    users: dict
    teams: dict
    events: dict
    tickets: dict

    def path(self, name):
        return f"/api/orgs/{self.org['id']}/events/{self.events[name]['id']}"


@pytest.fixture
async def world(shop):
    """Roots T and V; T > M > J, T > S. Events: none, T, M, J, S, V (published, one ticket type each)."""
    client, pool, owner, org = shop
    teams = {"T": await make_team(client, org, owner, "Toronto")}
    teams["V"] = await make_team(client, org, owner, "Vancouver")
    teams["M"] = await make_team(client, org, owner, "Music", teams["T"])
    teams["S"] = await make_team(client, org, owner, "Sports", teams["T"])
    teams["J"] = await make_team(client, org, owner, "Jazz", teams["M"])
    users = {name: await staff_member(client, org, owner) for name in (
        "flat", "toronto", "music_lead", "music", "sports", "multi", "sports_lead",
    )}
    users["outsider"] = await register(client)
    users["buyer"] = await register(client)
    for team, user, role in (
        ("T", "toronto", "member"), ("M", "music_lead", "lead"), ("M", "music", "member"),
        ("S", "sports", "member"), ("S", "multi", "member"), ("V", "multi", "member"), ("S", "sports_lead", "lead"),
    ):
        await joined(client, org, owner, teams[team], users[user], role)
    events, tickets = {}, {}
    for name in ("none", "T", "M", "J", "S", "V"):
        fields = {} if name == "none" else {"team_id": teams[name]["id"]}
        path, event = await new_event(client, f"/api/orgs/{org['id']}/events", owner, title=f"Event {name}", **fields)
        assert event["team_id"] == fields.get("team_id")
        tickets[name] = (await new_ticket(client, path, owner, price_cents=1000, quantity=20))["id"]
        events[name] = await publish(client, path, owner)
    return World(client, pool, org, owner, users, teams, events, tickets)


VISIBLE = {
    "owner": {"none", "T", "M", "J", "S", "V"},
    "flat": {"none", "T", "M", "J", "S", "V"},
    "toronto": {"none", "T", "M", "J", "S"},
    "music_lead": {"none", "M", "J"},
    "music": {"none", "M", "J"},
    "sports": {"none", "S"},
    "multi": {"none", "S", "V"},
}


def actor(world, name):
    return world.owner if name == "owner" else world.users[name]


# ---- Hierarchy ----

async def test_team_crud_depth_cycle_and_deletion(shop):
    client, pool, owner, org = shop
    staff = await staff_member(client, org, owner)
    lead = await staff_member(client, org, owner)
    member = await staff_member(client, org, owner)
    outsider = await register(client)
    other_owner = await register(client)
    other_org = await create_org(client, other_owner)
    foreign = await make_team(client, other_org, other_owner, "Foreign")

    # Root creation is owner-only; staff with no lead role is refused before body validation.
    assert_error(await client.post(teams_url(org), headers=headers(staff), json={"name": "Root"}), 403, "forbidden")
    assert_error(await client.post(teams_url(org), headers=headers(staff), json=[]), 403, "forbidden")
    assert_error(await client.post(teams_url(org), headers=headers(outsider), json={"name": "Root"}), 404, "not_found")
    assert_error(await client.post(teams_url(org)), 401, "unauthenticated")
    assert_error(await client.post(teams_url(org), headers=headers(owner), json={"name": ""}), 400, "validation_error")
    assert_error(await client.post(teams_url(org), headers=headers(owner), json={"name": "x", "extra": 1}), 400, "validation_error")
    assert_error(await client.post(teams_url(org), headers=headers(owner), json={"name": "x", "parent_team_id": 5}), 400, "validation_error")
    assert_error(await client.post(teams_url(org), headers=headers(owner), json={"name": "x", "parent_team_id": foreign["id"]}), 404, "not_found")
    assert_error(await client.post(teams_url(org), headers=headers(owner), json={"name": "x", "parent_team_id": "nope"}), 404, "not_found")

    levels = [await make_team(client, org, owner, "L1")]
    await joined(client, org, owner, levels[0], lead, "lead")
    await joined(client, org, owner, levels[0], member, "member")
    # A lead creates a child; an ancestor lead creates deeper descendants up to level five.
    for depth in range(2, 6):
        levels.append(await make_team(client, org, lead, f"L{depth}", levels[-1]))
    assert_error(await client.post(teams_url(org), headers=headers(lead), json={"name": "L6", "parent_team_id": levels[-1]["id"]}), 400, "team_too_deep")
    assert_error(await client.post(teams_url(org), headers=headers(owner), json={"name": "L6", "parent_team_id": levels[-1]["id"]}), 400, "team_too_deep")
    # Leads cannot create roots; members cannot create children; leads cannot create outside their subtree.
    assert_error(await client.post(teams_url(org), headers=headers(lead), json={"name": "Root"}), 403, "forbidden")
    assert_error(await client.post(teams_url(org), headers=headers(member), json={"name": "C", "parent_team_id": levels[0]["id"]}), 403, "forbidden")
    unrelated = await make_team(client, org, owner, "Unrelated")
    assert_error(await client.post(teams_url(org), headers=headers(lead), json={"name": "C", "parent_team_id": unrelated["id"]}), 403, "forbidden")

    # Any member lists every team; outsiders get 404. Pagination is oldest-first.
    listed = await pages(client, teams_url(org), member, limit=2)
    assert [team["id"] for team in listed] == [team["id"] for team in [*levels, unrelated]]
    assert set(listed[0]) == {"id", "org", "name", "parent_team_id", "created_at"}
    assert_error(await client.get(teams_url(org), headers=headers(outsider)), 404, "not_found")
    members = await pages(client, members_url(org, levels[0]), staff)
    assert members == [{"user": lead["user"], "role": "lead"}, {"user": member["user"], "role": "member"}]
    assert all(set(item["user"]) == {"id", "email", "name", "created_at"} for item in members)
    assert_error(await client.get(members_url(org, foreign), headers=headers(staff)), 404, "not_found")
    assert_error(await client.get(members_url(other_org, foreign), headers=headers(staff)), 404, "not_found")

    # PATCH: owner only, rename, reparent, explicit null, cycles and whole-subtree depth.
    patch = lambda team, actor, body: client.patch(f"{teams_url(org)}/{team['id']}", headers=headers(actor), json=body)  # noqa: E731
    assert_error(await patch(levels[1], lead, {"name": "Nope"}), 403, "forbidden")
    assert_error(await patch(foreign, owner, {"name": "Nope"}), 404, "not_found")
    assert_error(await patch(levels[1], owner, {}), 400, "validation_error")
    assert_error(await patch(levels[1], owner, {"name": None}), 400, "validation_error")
    assert_error(await patch(levels[1], owner, {"parent_team_id": levels[1]["id"]}), 400, "team_cycle")
    assert_error(await patch(levels[1], owner, {"parent_team_id": levels[3]["id"]}), 400, "team_cycle")
    assert_error(await patch(levels[0], owner, {"parent_team_id": levels[4]["id"]}), 400, "team_cycle")
    assert_error(await patch(levels[1], owner, {"parent_team_id": foreign["id"]}), 404, "not_found")
    # Moving L2 (a four-level subtree) under level-two U2 would make L5 level six: rejected atomically.
    u2 = await make_team(client, org, owner, "U2", unrelated)
    assert_error(await patch(levels[1], owner, {"name": "Renamed", "parent_team_id": u2["id"]}), 400, "team_too_deep")
    assert await query(pool, "SELECT name, parent_team_id FROM teams WHERE id = %s", (levels[1]["id"],)) == [("L2", levels[0]["id"])]
    renamed = await patch(levels[3], owner, {"name": "Renamed"})
    assert renamed.status_code == 200 and renamed.json()["team"]["parent_team_id"] == levels[2]["id"]
    moved = await patch(levels[3], owner, {"parent_team_id": unrelated["id"]})
    assert moved.status_code == 200 and moved.json()["team"] == {**renamed.json()["team"], "parent_team_id": unrelated["id"]}
    root = await patch(levels[3], owner, {"parent_team_id": None})
    assert root.status_code == 200 and root.json()["team"]["parent_team_id"] is None

    # DELETE: owner only, empty teams only (children or any event), memberships removed.
    remove = lambda team, actor: client.delete(f"{teams_url(org)}/{team['id']}", headers=headers(actor))  # noqa: E731
    assert_error(await remove(levels[0], lead), 403, "forbidden")
    assert_error(await remove(levels[0], owner), 409, "team_not_empty")
    holder = await make_team(client, org, owner, "Has event")
    path, _ = await new_event(client, f"/api/orgs/{org['id']}/events", owner, team_id=holder["id"])
    assert_error(await remove(holder, owner), 409, "team_not_empty")
    await client.post(f"{path}/cancel", headers=headers(owner))
    assert_error(await remove(holder, owner), 409, "team_not_empty")
    leaf = await make_team(client, org, owner, "Leaf", levels[0])
    await joined(client, org, owner, leaf, member)
    assert (await remove(leaf, owner)).status_code == 204
    assert await query(pool, "SELECT count(*) FROM team_memberships WHERE team_id = %s", (leaf["id"],)) == [(0,)]
    assert_error(await remove(leaf, owner), 404, "not_found")


async def test_memberships_first_last_team_and_escalation(shop):
    client, pool, owner, org = shop
    lead, a, b, c = [await staff_member(client, org, owner) for _ in range(4)]
    outsider = await register(client)
    root = await make_team(client, org, owner, "Root")
    child = await make_team(client, org, owner, "Child", root)
    other = await make_team(client, org, owner, "Other")

    # Rule 1: only org members can join.
    assert_error(await join(client, org, owner, root, outsider), 404, "not_found")
    assert_error(await client.post(members_url(org, root), headers=headers(owner), json={"user_id": "x" * 32, "role": "member"}), 404, "not_found")
    assert_error(await client.post(members_url(org, root), headers=headers(owner), json={"user_id": a["user"]["id"], "role": "boss"}), 400, "validation_error")
    assert_error(await client.post(members_url(org, root), headers=headers(owner), json={"role": "member"}), 400, "validation_error")
    await joined(client, org, owner, root, lead, "lead")
    await joined(client, org, owner, root, a)
    assert_error(await join(client, org, owner, root, a, "lead"), 409, "already_member")
    await joined(client, org, owner, other, b)

    # Non-managers get 403 before any body checks; outsiders 404.
    assert_error(await join(client, org, a, root, c), 403, "forbidden")
    assert_error(await client.post(members_url(org, root), headers=headers(a), json=[]), 403, "forbidden")
    assert_error(await join(client, org, outsider, root, c), 404, "not_found")
    # Leads can add existing subtree members, including as leads, but never a first team or an outside user.
    await joined(client, org, lead, child, a, "lead")
    assert_error(await join(client, org, lead, child, c), 403, "forbidden")
    assert_error(await join(client, org, lead, child, b), 403, "forbidden")
    assert_error(await join(client, org, lead, other, a), 403, "forbidden")
    assert_error(await join(client, org, lead, child, a), 409, "already_member")

    # Unrelated led branches do not combine: lead of `root` and of `other` cannot move b (only in other) into root.
    await joined(client, org, owner, other, lead, "lead")
    assert_error(await join(client, org, lead, child, b), 403, "forbidden")
    assert_error(await join(client, org, lead, other, a), 403, "forbidden")
    member_rows = await pages(client, members_url(org, child), b)
    assert member_rows == [{"user": a["user"], "role": "lead"}]

    # Removal: 404 for absent membership, last team only by owner (including self-removal).
    assert_error(await leave(client, org, lead, child, c), 404, "not_found")
    assert_error(await leave(client, org, b, root, a), 403, "forbidden")
    assert (await leave(client, org, lead, child, a)).status_code == 204
    assert_error(await leave(client, org, lead, root, a), 403, "forbidden")  # a's last team
    assert_error(await leave(client, org, lead, other, b), 403, "forbidden")  # b's last team
    assert (await leave(client, org, lead, other, lead)).status_code == 204  # lead still in root
    assert_error(await leave(client, org, lead, root, lead), 403, "forbidden")  # own last team
    assert (await leave(client, org, owner, root, a)).status_code == 204
    assert await query(pool, "SELECT count(*) FROM team_memberships WHERE user_id = %s", (a["user"]["id"],)) == [(0,)]

    # Removing an organization member removes all their team memberships and private access.
    await joined(client, org, owner, child, c)
    await joined(client, org, owner, other, c)
    assert (await client.delete(f"/api/orgs/{org['id']}/members/{c['user']['id']}", headers=headers(owner))).status_code == 204
    assert await query(pool, "SELECT count(*) FROM team_memberships WHERE user_id = %s", (c["user"]["id"],)) == [(0,)]
    assert_error(await client.get(teams_url(org), headers=headers(c)), 404, "not_found")
    assert_error(await join(client, org, owner, root, c), 404, "not_found")
    # Owners can belong to teams; that changes nothing for them.
    await joined(client, org, owner, child, owner, "member")
    events = await new_event(client, f"/api/orgs/{org['id']}/events", owner, team_id=other["id"])
    assert (await client.get(events[0], headers=headers(owner))).status_code == 200


# ---- Cross-module authorization ----

async def test_event_visibility_matrix_lists_and_details(world):
    client, org = world.client, world.org
    for name, visible in VISIBLE.items():
        account = actor(world, name)
        listed = await pages(client, f"/api/orgs/{org['id']}/events", account, limit=2)
        assert {event["title"].removeprefix("Event ") for event in listed} == visible, name
        for event in world.events:
            response = await client.get(world.path(event), headers=headers(account))
            if event in visible:
                assert response.status_code == 200 and response.json()["event"]["team_id"] == world.events[event]["team_id"]
            else:
                assert_error(response, 404, "not_found")
    for account in (world.users["outsider"], world.users["buyer"]):
        assert_error(await client.get(world.path("V"), headers=headers(account)), 404, "not_found")
    # Public routes are unaffected and include team_id.
    public = await pages(client, "/api/events", world.users["sports"], org=org["slug"])
    assert {event["id"] for event in public} == {event["id"] for event in world.events.values()}
    detail = (await client.get(f"/api/events/{world.events['V']['id']}")).json()["event"]
    assert detail["team_id"] == world.teams["V"]["id"]


async def test_hidden_mutations_are_404_and_visible_forbidden_are_403(world):
    client, sports, music_lead = world.client, world.users["sports"], world.users["music_lead"]
    hidden = world.path("M")
    for method, suffix, kwargs in (
        ("patch", "", {"json": {"title": "x"}}),
        ("post", "/publish", {}),
        ("post", "/ticket-types", {"json": {"name": "x", "price_cents": 0, "quantity": 1}}),
        ("patch", f"/ticket-types/{world.tickets['M']}", {"json": {"quantity": 5}}),
        ("post", "/cancel", {}),
        ("post", "/check-in", {"json": {"code": "x"}}),
        ("get", "/attendees", {}),
        ("get", "/attendees.csv", {}),
        ("post", "/attendees/import", {"files": {"file": ("a.csv", csv_file(("a@example.test", "A", "General")), "text/csv")}}),
        ("put", "/cover", {"files": {"file": ("c.png", image_bytes("PNG"), "image/png")}}),
    ):
        response = await getattr(client, method)(hidden + suffix, headers=headers(sports), **kwargs)
        assert_error(response, 404, "not_found")
    # Visible but forbidden: cancellation stays owner-only even for leads; visible ordinary edits succeed.
    assert_error(await client.post(world.path("J") + "/cancel", headers=headers(music_lead)), 403, "forbidden")
    ok = await client.patch(world.path("J"), headers=headers(music_lead), json={"title": "Event J"})
    assert ok.status_code == 200 and ok.json()["event"]["team_id"] == world.teams["J"]["id"]
    ticket = await new_ticket(client, world.path("S"), sports, name="Extra", quantity=3)
    assert ticket["name"] == "Extra"
    assert (await client.patch(f"{world.path('S')}/ticket-types/{ticket['id']}", headers=headers(sports), json={"quantity": 4})).status_code == 200
    assert (await client.patch(world.path("none"), headers=headers(sports), json={"title": "Event none"})).status_code == 200

    # Attendee, check-in, CSV and cover routes work for a visible event.
    buyer = world.users["buyer"]
    purchase = await bought(client, world.events["S"], buyer, world.tickets["S"])
    code = purchase["tickets"][0]["code"]
    assert (await scan(client, world.path("S"), sports, code)).status_code == 200
    assert len((await attendees(client, world.path("S"), sports))["items"]) == 1
    assert (await upload_csv(client, world.path("S"), sports, csv_file(("guest@example.test", "Guest", "Extra")))).status_code == 200
    export = await client.get(world.path("S") + "/attendees.csv", headers=headers(sports))
    assert export.status_code == 200 and export.text.count("\n") == 3
    cover = await upload_cover(client, world.path("S"), sports, image_bytes("PNG"))
    assert cover.status_code == 200
    public_cover = await client.get(cover.json()["cover_url"])
    assert public_cover.status_code == 200 and public_cover.headers["content-type"] == "image/png"


async def test_event_create_and_reassignment_rules(world):
    client, org, teams = world.client, world.org, world.teams
    url = f"/api/orgs/{org['id']}/events"
    sports, flat, music, music_lead = (world.users[name] for name in ("sports", "flat", "music", "music_lead"))
    other_owner = await register(client)
    foreign = await make_team(client, await create_org(client, other_owner), other_owner, "Foreign")

    async def create_with(account, team_id, status):
        response = await client.post(url, headers=headers(account), json={
            "title": "New", "description": "d", "timezone": "UTC",
            "starts_at_local": "2030-01-01T10:00", "ends_at_local": "2030-01-01T12:00", "team_id": team_id,
        })
        assert response.status_code == status, response.text
        return response

    assert (await create_with(sports, teams["S"]["id"], 201)).json()["event"]["team_id"] == teams["S"]["id"]
    assert (await create_with(sports, None, 201)).json()["event"]["team_id"] is None
    assert_error(await create_with(sports, teams["M"]["id"], 403), 403, "forbidden")
    assert_error(await create_with(sports, teams["T"]["id"], 403), 403, "forbidden")
    assert_error(await create_with(flat, foreign["id"], 404), 404, "not_found")
    assert_error(await create_with(flat, 7, 400), 400, "validation_error")
    assert (await create_with(flat, teams["V"]["id"], 201)).json()["event"]["team_id"] == teams["V"]["id"]
    assert (await create_with(music_lead, teams["J"]["id"], 201)).json()["event"]["team_id"] == teams["J"]["id"]
    # 404 for an unknown team precedes 403 and other field validation.
    bad = await client.post(url, headers=headers(sports), json={"team_id": foreign["id"], "title": 1})
    assert_error(bad, 404, "not_found")
    bad = await client.post(url, headers=headers(sports), json={"team_id": teams["M"]["id"], "title": 1})
    assert_error(bad, 403, "forbidden")

    move = lambda name, account, team_id: client.patch(world.path(name), headers=headers(account), json={"team_id": team_id})  # noqa: E731
    # Leads move between teams they lead, never to no team; members and team-less staff cannot move.
    assert (await move("J", music_lead, teams["M"]["id"])).json()["event"]["team_id"] == teams["M"]["id"]
    assert (await move("J", music_lead, teams["J"]["id"])).json()["event"]["team_id"] == teams["J"]["id"]
    assert_error(await move("J", music_lead, None), 403, "forbidden")
    assert_error(await move("J", music_lead, teams["S"]["id"]), 403, "forbidden")
    assert_error(await move("J", music, teams["M"]["id"]), 403, "forbidden")
    assert_error(await move("J", flat, teams["M"]["id"]), 403, "forbidden")
    assert_error(await move("none", music_lead, teams["M"]["id"]), 403, "forbidden")  # nobody leads "no team"
    assert_error(await move("J", sports, teams["S"]["id"]), 404, "not_found")  # invisible
    assert_error(await move("J", music_lead, foreign["id"]), 404, "not_found")
    # An unchanged team_id is not a change, so ordinary editors may send it.
    same = await client.patch(world.path("J"), headers=headers(music), json={"team_id": teams["J"]["id"], "title": "Event J"})
    assert same.status_code == 200
    same = await client.patch(world.path("none"), headers=headers(flat), json={"team_id": None})
    assert same.status_code == 200 and same.json()["event"]["team_id"] is None
    # Owners move anything anywhere, including to and from no team; other fields are preserved.
    before = (await client.get(world.path("M"), headers=headers(world.owner))).json()["event"]
    moved = (await move("M", world.owner, None)).json()["event"]
    assert moved == {**before, "team_id": None}
    assert (await move("M", world.owner, teams["V"]["id"])).json()["event"]["team_id"] == teams["V"]["id"]
    # Reassignment takes effect immediately: music staff lose it, multi (V member) gains it.
    assert_error(await client.get(world.path("M"), headers=headers(music)), 404, "not_found")
    assert (await client.get(world.path("M"), headers=headers(world.users["multi"]))).status_code == 200


async def test_reparenting_and_cursor_reuse_apply_current_scope(world):
    client, org, owner = world.client, world.org, world.owner
    toronto, multi = world.users["toronto"], world.users["multi"]
    url = f"/api/orgs/{org['id']}/events"
    first = (await client.get(url, headers=headers(toronto), params={"limit": 1})).json()
    assert first["items"][0]["title"] == "Event none"
    # Move Sports under Vancouver: Toronto members lose S immediately, and the old cursor cannot recover it.
    assert (await client.patch(f"{teams_url(org)}/{world.teams['S']['id']}", headers=headers(owner),
                               json={"parent_team_id": world.teams["V"]["id"]})).status_code == 200
    items, cursor = [], first["next_cursor"]
    while cursor:
        body = (await client.get(url, headers=headers(toronto), params={"cursor": cursor})).json()
        items.extend(body["items"])
        cursor = body["next_cursor"]
    assert {event["title"] for event in items} == {"Event T", "Event M", "Event J"}
    assert_error(await client.get(world.path("S"), headers=headers(toronto)), 404, "not_found")
    assert (await client.get(world.path("S"), headers=headers(multi))).status_code == 200
    # The owner removes a staff member's last team: rule 3 applies again and they see everything.
    sports = world.users["sports"]
    assert (await leave(client, org, owner, world.teams["S"], sports)).status_code == 204
    assert len(await pages(client, url, sports)) == 6


async def test_order_action_keeps_visibility_during_concurrent_membership_removal(world, monkeypatch):
    client, org, owner = world.client, world.org, world.owner
    buyer, staff = world.users["buyer"], world.users["sports"]
    order = created(await create(client, world.events["M"], buyer, line(world.tickets["M"])))["order"]
    role_read, resume = asyncio.Event(), asyncio.Event()
    original = order_routes.organization_role

    async def pause_after_role(connection, org_id, actor_id):
        role = await original(connection, org_id, actor_id)
        if actor_id == staff["user"]["id"]:
            role_read.set()
            await resume.wait()
        return role

    monkeypatch.setattr(order_routes, "organization_role", pause_after_role)
    async with asyncio.timeout(5), asyncio.TaskGroup() as requests:
        payment = requests.create_task(pay(client, order, staff))
        await role_read.wait()
        try:
            removed = await client.delete(f"/api/orgs/{org['id']}/members/{staff['user']['id']}", headers=headers(owner))
            assert removed.status_code == 204
        finally:
            resume.set()
    assert_error(payment.result(), 404, "not_found")
    assert (await client.get(order_path(order), headers=headers(buyer))).json()["order"]["status"] == "pending"


async def test_orders_buyers_refunds_and_scoped_ledger(world):
    client, pool, org, owner = world.client, world.pool, world.org, world.owner
    buyer, sports, music, music_lead = (world.users[name] for name in ("buyer", "sports", "music", "music_lead"))
    purchases = {name: await bought(client, world.events[name], buyer, world.tickets[name], 2) for name in world.events}
    # A team-restricted staff member who also buys keeps full access to their own orders and tickets.
    own = await bought(client, world.events["V"], sports, world.tickets["V"])
    assert (await client.get(order_path(own["order"]), headers=headers(sports))).status_code == 200
    assert [o["id"] for o in await pages(client, "/api/me/orders", sports)] == [own["order"]["id"]]
    assert len(await pages(client, "/api/me/tickets", sports)) == 1

    orders_url = f"/api/orgs/{org['id']}/orders"
    by_event = {purchase["order"]["id"]: name for name, purchase in purchases.items()}
    by_event[own["order"]["id"]] = "V"
    for name, visible in VISIBLE.items():
        listed = await pages(client, orders_url, actor(world, name), limit=1)
        assert {by_event[o["id"]] for o in listed} == visible, name
    # Another buyer's order: visible event -> detail 200, pay/cancel 403; hidden event -> 404 everywhere.
    visible_order, hidden_order = purchases["S"]["order"], purchases["M"]["order"]
    assert (await client.get(order_path(visible_order), headers=headers(sports))).status_code == 200
    assert_error(await pay(client, visible_order, sports), 403, "forbidden")
    assert_error(await client.post(order_path(visible_order) + "/cancel", headers=headers(sports)), 403, "forbidden")
    assert_error(await client.get(order_path(hidden_order), headers=headers(sports)), 404, "not_found")
    assert_error(await pay(client, hidden_order, sports), 404, "not_found")
    assert_error(await client.post(order_path(hidden_order) + "/cancel", headers=headers(sports)), 404, "not_found")

    # Refunds: owner anywhere; lead only for led events; covered members and team-less staff never.
    def ids(name):
        return [ticket["id"] for ticket in purchases[name]["tickets"]]
    assert (await refund(client, org, purchases["J"]["order"], music_lead, ids("J")[:1])).status_code == 201
    assert (await refund(client, org, purchases["M"]["order"], music_lead, ids("M")[:1])).status_code == 201
    assert_error(await refund(client, org, purchases["none"]["order"], music_lead, ids("none")[:1]), 403, "forbidden")
    assert_error(await refund(client, org, purchases["T"]["order"], music_lead, ids("T")[:1]), 404, "not_found")
    assert_error(await refund(client, org, purchases["M"]["order"], music, ids("M")[1:]), 403, "forbidden")
    assert_error(await refund(client, org, purchases["M"]["order"], world.users["toronto"], ids("M")[1:]), 403, "forbidden")
    assert_error(await refund(client, org, purchases["S"]["order"], world.users["flat"], ids("S")[:1]), 403, "forbidden")
    assert (await refund(client, org, purchases["S"]["order"], world.users["sports_lead"], ids("S")[:1])).status_code == 201
    assert (await refund(client, org, purchases["T"]["order"], owner, ids("T")[:1])).status_code == 201

    # Ledger: owner sees all; leads see led events only with a matching summary; others 403.
    full = await pages(client, f"/api/orgs/{org['id']}/ledger", owner)
    led = await pages(client, f"/api/orgs/{org['id']}/ledger", music_lead, limit=1)
    led_orders = {purchases["M"]["order"]["id"], purchases["J"]["order"]["id"]}
    assert {entry["order"] for entry in led} == led_orders
    assert [entry for entry in full if entry["order"] in led_orders] == led
    summary = (await ledger(client, org, music_lead)).json()["summary"]
    gross = sum(e["amount_cents"] for e in led if e["type"] == "payment")
    refunded = sum(e["amount_cents"] for e in led if e["type"] == "refund")
    assert summary == {"gross_cents": gross, "refunded_cents": refunded, "net_cents": gross - refunded, "fees_cents": 0, "tax_cents": 0}
    assert (gross, refunded) == (4000, 2000)
    for name in ("music", "flat", "sports", "toronto"):
        assert_error(await ledger(client, org, world.users[name]), 403, "forbidden")
    assert_error(await ledger(client, org, world.users["outsider"]), 404, "not_found")
    # A lead who leads no events still sees an empty, consistent ledger.
    await finance_reconcile(pool, org)


async def test_cross_tenant_isolation(world):
    client, org = world.client, world.org
    other_owner = await register(client)
    other = await create_org(client, other_owner)
    other_team = await make_team(client, other, other_owner, "Other")
    lead = world.users["music_lead"]
    assert_error(await client.get(members_url(org, other_team), headers=headers(lead)), 404, "not_found")
    assert_error(await client.get(teams_url(other), headers=headers(lead)), 404, "not_found")
    assert_error(await join(client, other, other_owner, other_team, lead), 404, "not_found")
    assert_error(await client.patch(f"{teams_url(other)}/{world.teams['M']['id']}", headers=headers(other_owner), json={"name": "x"}), 404, "not_found")
    assert_error(await client.delete(f"{teams_url(other)}/{world.teams['M']['id']}/members/{lead['user']['id']}", headers=headers(other_owner)), 404, "not_found")
    assert_error(await client.post(teams_url(other), headers=headers(other_owner), json={"name": "x", "parent_team_id": world.teams["M"]["id"]}), 404, "not_found")
    # The database also rejects a cross-organization parent or event assignment.
    assert await query(world.pool, """
        SELECT count(*) FROM events e JOIN teams t ON t.id = e.team_id WHERE e.organization_id <> t.organization_id
    """) == [(0,)]


# ---- Concurrency: overlapping HTTP requests behind the real organization lock ----

async def org_race(pool, org, requests, minimum=2):
    return await verified_overlap(pool, org_guard(org), requests, waiting_for=ORG_LOCK_QUERY, minimum=minimum)


async def test_a_reciprocal_reparenting_cannot_cycle(shop):
    client, pool, owner, org = shop
    first, second = await make_team(client, org, owner, "A"), await make_team(client, org, owner, "B")
    patch = lambda team, parent: client.patch(f"{teams_url(org)}/{team['id']}", headers=headers(owner), json={"parent_team_id": parent["id"]})  # noqa: E731
    responses = await org_race(pool, org, [patch(first, second), patch(second, first)])
    assert sorted(r.status_code for r in responses) == [200, 400]
    assert_error(next(r for r in responses if r.status_code == 400), 400, "team_cycle")
    parents = dict(await query(pool, "SELECT id, parent_team_id FROM teams WHERE organization_id = %s", (org["id"],)))
    assert list(parents.values()).count(None) == 1


async def test_b_concurrent_hierarchy_changes_respect_depth(shop):
    client, pool, owner, org = shop
    chain = [await make_team(client, org, owner, "C1")]
    for depth in range(2, 4):
        chain.append(await make_team(client, org, owner, f"C{depth}", chain[-1]))
    other = [await make_team(client, org, owner, "D1")]
    other.append(await make_team(client, org, owner, "D2", other[-1]))
    # Each change alone fits five levels; together they would create level six.
    responses = await org_race(pool, org, [
        client.patch(f"{teams_url(org)}/{other[0]['id']}", headers=headers(owner), json={"parent_team_id": chain[-1]["id"]}),
        client.post(teams_url(org), headers=headers(owner), json={"name": "D3", "parent_team_id": other[-1]["id"]}),
    ])
    assert sorted(r.status_code for r in responses) in ([200, 400], [201, 400])
    assert any(r.status_code == 400 and r.json()["error"]["code"] == "team_too_deep" for r in responses)
    ((deepest,),) = await query(pool, """
        WITH RECURSIVE d (id, level) AS (
            SELECT id, 1 FROM teams WHERE organization_id = %s AND parent_team_id IS NULL
            UNION ALL SELECT t.id, d.level + 1 FROM teams t JOIN d ON t.parent_team_id = d.id)
        SELECT max(level) FROM d
    """, (org["id"],))
    assert deepest <= 5


@pytest.mark.parametrize("trial", [1, 2])
async def test_c_concurrent_removals_keep_owner_only_last_team(shop, trial):
    client, pool, owner, org = shop
    lead, target = await staff_member(client, org, owner), await staff_member(client, org, owner)
    root = await make_team(client, org, owner, "Root")
    first, second = await make_team(client, org, owner, "X", root), await make_team(client, org, owner, "Y", root)
    await joined(client, org, owner, root, lead, "lead")
    for team in (first, second):
        await joined(client, org, owner, team, target)
    responses = await org_race(pool, org, [leave(client, org, lead, team, target) for team in (first, second)])
    assert sorted(r.status_code for r in responses) == [204, 403]
    assert await query(pool, "SELECT count(*) FROM team_memberships WHERE user_id = %s", (target["user"]["id"],)) == [(1,)]


@pytest.mark.parametrize("trial", [1, 2])
async def test_d_org_removal_races_team_addition(shop, trial):
    client, pool, owner, org = shop
    target = await staff_member(client, org, owner)
    teams = [await make_team(client, org, owner, f"T{i}") for i in range(3)]
    await joined(client, org, owner, teams[0], target)
    responses = await org_race(pool, org, [
        client.delete(f"/api/orgs/{org['id']}/members/{target['user']['id']}", headers=headers(owner)),
        join(client, org, owner, teams[1], target),
        join(client, org, owner, teams[2], target),
    ], minimum=3)
    assert responses[0].status_code == 204
    assert all(r.status_code in (201, 404) for r in responses[1:])
    assert await query(pool, "SELECT count(*) FROM team_memberships WHERE user_id = %s", (target["user"]["id"],)) == [(0,)]


async def test_e_team_deletion_races_child_and_event_assignment(shop):
    client, pool, owner, org = shop
    for contender in ("child", "event"):
        team = await make_team(client, org, owner, "Doomed")
        if contender == "child":
            other = client.post(teams_url(org), headers=headers(owner), json={"name": "Kid", "parent_team_id": team["id"]})
        else:
            path, _ = await new_event(client, f"/api/orgs/{org['id']}/events", owner)
            other = client.patch(path, headers=headers(owner), json={"team_id": team["id"]})
        responses = await org_race(pool, org, [client.delete(f"{teams_url(org)}/{team['id']}", headers=headers(owner)), other])
        statuses = sorted(r.status_code for r in responses)
        assert statuses in ([200, 409], [201, 409], [204, 404]), statuses
        exists = await query(pool, "SELECT count(*) FROM teams WHERE id = %s", (team["id"],))
        assert exists == [(0,)] if statuses == [204, 404] else exists == [(1,)]
    assert await query(pool, """
        SELECT count(*) FROM events e LEFT JOIN teams t ON t.id = e.team_id WHERE e.team_id IS NOT NULL AND t.id IS NULL
    """) == [(0,)]


async def test_f_reassignment_races_staff_mutation(world):
    client, pool, org = world.client, world.pool, world.org
    sports = world.users["sports"]
    responses = await org_race(pool, org, [
        client.patch(world.path("S"), headers=headers(world.owner), json={"team_id": world.teams["V"]["id"]}),
        client.patch(world.path("S"), headers=headers(sports), json={"title": "Staff edit"}),
    ])
    assert responses[0].status_code == 200
    (title,) = (await query(pool, "SELECT title FROM events WHERE id = %s", (world.events["S"]["id"],)))[0]
    if responses[1].status_code == 200:
        assert title == "Staff edit"  # staff committed first, while still covering the event
    else:
        assert_error(responses[1], 404, "not_found")
        assert title == "Event S"


@pytest.mark.parametrize("trial", [1, 2])
async def test_g_lead_removal_races_refund(world, trial):
    client, pool, org, owner = world.client, world.pool, world.org, world.owner
    lead = world.users["music_lead"]
    purchase = await bought(client, world.events["M"], world.users["buyer"], world.tickets["M"])
    # music_lead also joins T so the owner's removal from M is not their last team.
    await joined(client, org, owner, world.teams["T"], lead, "member")
    responses = await org_race(pool, org, [
        leave(client, org, owner, world.teams["M"], lead),
        refund(client, org, purchase["order"], lead, [purchase["tickets"][0]["id"]]),
    ])
    assert responses[0].status_code == 204
    refunds = await query(pool, "SELECT count(*) FROM refunds WHERE order_id = %s", (purchase["order"]["id"],))
    if responses[1].status_code == 201:
        assert refunds == [(1,)]  # refund serialized before the removal
    else:
        assert_error(responses[1], 403, "forbidden")  # still covers M through T, but no longer leads it
        assert refunds == [(0,)]
    await finance_reconcile(pool, org)


async def test_h_reparenting_races_lead_operations(world):
    client, pool, org, owner = world.client, world.pool, world.org, world.owner
    lead = world.users["sports_lead"]
    purchase = await bought(client, world.events["S"], world.users["buyer"], world.tickets["S"])
    # A lead of S acts on S's event while the owner moves the event under M (which sports_lead does not lead).
    responses = await org_race(pool, org, [
        client.patch(world.path("S"), headers=headers(owner), json={"team_id": world.teams["M"]["id"]}),
        refund(client, org, purchase["order"], lead, [purchase["tickets"][0]["id"]]),
        client.post(f"{teams_url(org)}", headers=headers(lead), json={"name": "Sub", "parent_team_id": world.teams["S"]["id"]}),
    ], minimum=3)
    assert responses[0].status_code == 200
    assert responses[2].status_code == 201  # team management is unaffected by event movement
    refunds = await query(pool, "SELECT count(*) FROM refunds WHERE order_id = %s", (purchase["order"]["id"],))
    assert (responses[1].status_code, refunds) in ((201, [(1,)]), (404, [(0,)]))
    await finance_reconcile(pool, org)


async def test_i_staff_buying_and_check_in_invariants_with_teams(world):
    client, pool = world.client, world.pool
    buyers = [await register(client) for _ in range(10)]
    orders = [created(await create(client, world.events["J"], buyer, line(world.tickets["J"], 2)))["order"] for buyer in buyers]
    paid = [await pay(client, order, buyer) for order, buyer in zip(orders, buyers, strict=True)]
    assert all(response.status_code == 200 for response in paid)
    codes = [ticket["code"] for response in paid for ticket in response.json()["tickets"]]
    scans = await asyncio.gather(*(scan(client, world.path("J"), world.users["music"], code) for code in codes for _ in range(2)))
    assert sorted(r.status_code for r in scans) == [200] * 20 + [409] * 20
    assert await query(pool, "SELECT held, sold FROM ticket_types WHERE id = %s", (world.tickets["J"],)) == [(0, 20)]
    assert_error(await scan(client, world.path("J"), world.users["sports"], codes[0]), 404, "not_found")


@pytest.mark.parametrize("trial", [1, 2])
async def test_h_team_reparenting_races_ancestor_lead_refund(world, trial):
    client, pool, org, owner = world.client, world.pool, world.org, world.owner
    lead = world.users["flat"]
    await joined(client, org, owner, world.teams["T"], lead, "lead")
    purchase = await bought(client, world.events["S"], world.users["buyer"], world.tickets["S"])
    # Moving Sports from Toronto to Vancouver removes the Toronto lead's authority over the Sports event.
    responses = await org_race(pool, org, [
        client.patch(f"{teams_url(org)}/{world.teams['S']['id']}", headers=headers(owner),
                     json={"parent_team_id": world.teams["V"]["id"]}),
        refund(client, org, purchase["order"], lead, [purchase["tickets"][0]["id"]]),
    ])
    assert responses[0].status_code == 200
    refunds = await query(pool, "SELECT count(*) FROM refunds WHERE order_id = %s", (purchase["order"]["id"],))
    if responses[1].status_code == 201:
        assert refunds == [(1,)]
    else:
        assert_error(responses[1], 404, "not_found")
        assert refunds == [(0,)]
    assert_error(await refund(client, org, purchase["order"], lead, [purchase["tickets"][0]["id"]]), 404, "not_found")
    await finance_reconcile(pool, org)
