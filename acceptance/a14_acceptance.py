"""A14 independent Addendum B black-box acceptance suite for Gatehouse.

Talks to a running API over HTTP only, using the organizer's published contract
(Build spec, Addendum A, Addendum B). Stdlib only; Python 3.9+. Expected money values
come from the independent oracle in oracle.py, never from application code.

Usage against a disposable Compose project:
    python3 -I a14_acceptance.py --base http://127.0.0.1:18080 [--only B02] [--list]

Optional environment:
    A14_HOLD_SECONDS=5       target runs with ORDER_HOLD_SECONDS=5 -> enables expiry cases
    A14_RECEIVER_BIND=0.0.0.0:9099 and A14_RECEIVER_URL=http://host.lima.internal:9099/hook
                             local webhook receiver reachable from the API, whose host is in
                             WEBHOOK_ALLOWED_HOSTS -> enables webhook body checks

Result kinds: PASS, FAIL (inspect the assertion or fixture), INTERP (inspect the
assertion against DECISIONS.md), SKIP.
"""

import argparse
import json
import os
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oracle  # noqa: E402  (independent calculator in the same folder)

BASE = "http://127.0.0.1:8080"
RUN = uuid.uuid4().hex[:8]
HOLD = int(os.environ.get("A14_HOLD_SECONDS", "0") or 0)
PASSWORD = "a14-Passw0rd-long"
OK_CARD = "4242424242424242"
FUTURE_START = "2027-09-01T19:00"
FUTURE_END = "2027-09-01T23:00"
_counter = [0]
_lock = threading.Lock()


def uniq(prefix):
    with _lock:
        _counter[0] += 1
        return f"{prefix}-{RUN}-{_counter[0]}"


class Skip(Exception):
    pass


class Resp:
    def __init__(self, status, body, headers):
        self.status, self.text, self.headers = status, body, headers
        try:
            self.json = json.loads(body) if body else None
        except ValueError:
            self.json = None

    @property
    def code(self):
        try:
            return self.json["error"]["code"]
        except (TypeError, KeyError):
            return None

    def __repr__(self):
        return f"<{self.status} {self.text[:300]}>"


TIMEOUT = [30.0]


def call(method, path, token=None, body=None, key=None, raw=None, content_type=None, timeout=None):
    headers = {"Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if key is not None:
        headers["Idempotency-Key"] = key
    if raw is not None:
        data, headers["Content-Type"] = raw, content_type
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout or TIMEOUT[0]) as r:
            return Resp(r.status, r.read().decode("utf-8", "replace"), r.headers)
    except urllib.error.HTTPError as e:
        return Resp(e.code, e.read().decode("utf-8", "replace"), e.headers)


def expect(resp, status, code=None, what=""):
    assert resp.status == status, f"{what} expected {status} {code or ''}, got {resp!r}"
    if code is not None:
        assert resp.code == code, f"{what} expected code {code}, got {resp!r}"
    return resp.json


def no_5xx(resps):
    bad = [r for r in resps if r.status >= 500]
    assert not bad, f"{len(bad)} server errors, first {bad[0]!r}"


# --------------------------------------------------------------------------- fixtures

class User:
    def __init__(self, email=None, name=None):
        self.email = email or f"{uniq('u')}@example.com"
        r = call("POST", "/api/auth/register", body={"email": self.email, "password": PASSWORD,
                                                     "name": name or "A14 User"})
        data = expect(r, 201, what="register")
        self.token, self.id = data["token"], data["user"]["id"]


class Org:
    """An owner, an org and helpers; each case builds its own so ledgers are isolated."""

    def __init__(self):
        self.owner = User(name="A14 Owner")
        r = call("POST", "/api/orgs", self.owner.token, {"name": "A14 Org", "slug": uniq("a14").lower()})
        self.id = expect(r, 201, what="create org")["org"]["id"]

    def p(self, suffix=""):
        return f"/api/orgs/{self.id}{suffix}"

    def event(self, tax_rate_bps=None, team_id=None, token=None, **extra):
        body = {"title": "A14 Event", "description": "acceptance", "timezone": "UTC",
                "starts_at_local": FUTURE_START, "ends_at_local": FUTURE_END, **extra}
        if tax_rate_bps is not None:
            body["tax_rate_bps"] = tax_rate_bps
        if team_id is not None:
            body["team_id"] = team_id
        return expect(call("POST", self.p("/events"), token or self.owner.token, body), 201, what="create event")["event"]

    def tt(self, event_id, name="GA", price=1000, quantity=100, fee=None, seats=None, max_per_order=None):
        body = {"name": name, "price_cents": price}
        if seats is not None:
            body["seats"] = seats
        else:
            body["quantity"] = quantity
        if fee is not None:
            body["fee_cents"] = fee
        if max_per_order is not None:
            body["max_per_order"] = max_per_order
        r = call("POST", self.p(f"/events/{event_id}/ticket-types"), self.owner.token, body)
        return expect(r, 201, what="create ticket type")["ticket_type"]

    def publish(self, event_id):
        expect(call("POST", self.p(f"/events/{event_id}/publish"), self.owner.token), 200, what="publish")

    def promo(self, event_id, code, dtype="percent", value=10, token=None, **extra):
        body = {"code": code, "discount_type": dtype, "discount_value": value, **extra}
        r = call("POST", self.p(f"/events/{event_id}/promo-codes"), token or self.owner.token, body)
        return expect(r, 201, what="create promo")["promo_code"]

    def promo_get(self, event_id, promo_id):
        items = list_all(self.p(f"/events/{event_id}/promo-codes"), self.owner.token)
        return next(i for i in items if i["id"] == promo_id)

    def refund(self, order_id, ticket_ids, key=None):
        return call("POST", self.p(f"/orders/{order_id}/refunds"), self.owner.token,
                    {"ticket_ids": ticket_ids}, key=key or uniq("rk"))

    def ledger(self):
        return expect(call("GET", self.p("/ledger"), self.owner.token), 200, what="ledger")

    def cancel_event(self, event_id):
        return expect(call("POST", self.p(f"/events/{event_id}/cancel"), self.owner.token), 200, what="cancel")

    def order_as_owner(self, order_id):
        return expect(call("GET", f"/api/orders/{order_id}", self.owner.token), 200, what="owner order view")


def order(user, event_id, items, promo=None, key=None):
    body = {"items": items}
    if promo is not None:
        body["promo_code"] = promo
    return call("POST", f"/api/events/{event_id}/orders", user.token, body, key=key or uniq("k"))


def pay(user, order_id):
    return expect(call("POST", f"/api/orders/{order_id}/pay", user.token, {"card_number": OK_CARD}), 200, what="pay")


def buy(user, event_id, items, promo=None):
    data = expect(order(user, event_id, items, promo), 201, what="order")
    if data["order"]["status"] == "pending":
        data = pay(user, data["order"]["id"])
    return data


def list_all(path, token=None, limit=None):
    items, cursor = [], None
    for _ in range(200):
        q = []
        if limit:
            q.append(f"limit={limit}")
        if cursor:
            q.append(f"cursor={urllib.request.quote(cursor, safe='')}")
        sep = "&" if "?" in path else "?"
        data = expect(call("GET", path + (sep + "&".join(q) if q else ""), token), 200, what=f"list {path}")
        items += data["items"]
        cursor = data.get("next_cursor")
        if not cursor:
            return items
    raise AssertionError("pagination did not terminate")


def money(o):
    return {k: o.get(k) for k in ("subtotal_cents", "discount_cents", "fees_cents", "tax_cents", "total_cents")}


def ticket_money(tickets):
    return sorted((t.get("price_paid_cents"), t.get("fee_cents"), t.get("tax_cents")) for t in tickets)


def oracle_ticket_money(o):
    return sorted((t.price_paid_cents, t.fee_cents, t.tax_cents) for t in o.tickets)


def seat_map(event_id, tt_id):
    return {s["label"]: s["status"] for s in list_all(f"/api/events/{event_id}/ticket-types/{tt_id}/seats")}


def concurrently(fns):
    barrier = threading.Barrier(len(fns))

    def run(fn):
        barrier.wait()
        return fn()

    with ThreadPoolExecutor(max_workers=len(fns)) as pool:
        return list(pool.map(run, fns))


def wait_for(fn, seconds, what):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.5)
    raise AssertionError(f"timed out waiting for {what}")


def need_hold():
    if not HOLD or HOLD > 15:
        raise Skip("set A14_HOLD_SECONDS (<=15) and run the target with that ORDER_HOLD_SECONDS")


def multipart_csv(text):
    boundary = "a14" + uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.csv\"\r\n"
            f"Content-Type: text/csv\r\n\r\n{text}\r\n--{boundary}--\r\n").encode()
    return body, f"multipart/form-data; boundary={boundary}"


def assert_ledger(org, expected):
    summary = org.ledger()["summary"]
    got = {k: summary.get(k) for k in expected}
    assert got == expected, f"ledger summary {got} != oracle {expected}"


def basic_event(org, price=1000, fee=None, tax=None, quantity=100, name="GA", max_per_order=None):
    ev = org.event(tax_rate_bps=tax)
    tt = org.tt(ev["id"], name=name, price=price, fee=fee, quantity=quantity, max_per_order=max_per_order)
    org.publish(ev["id"])
    return ev, tt


# --------------------------------------------------------------------------- registry

CASES = []


def case(cid, title, interp=False):
    def wrap(fn):
        CASES.append((cid, title, interp, fn))
        return fn
    return wrap


# =========================================================================== B01 fees and tax

@case("B01-01", "fee_cents and tax_rate_bps default to 0 and appear on public responses")
def _():
    org = Org()
    ev, tt = basic_event(org)
    assert ev.get("tax_rate_bps") == 0, ev
    assert tt.get("fee_cents") == 0, tt
    pub = expect(call("GET", f"/api/events/{ev['id']}"), 200)
    assert pub["event"].get("tax_rate_bps") == 0 and pub["ticket_types"][0].get("fee_cents") == 0, pub


@case("B01-02", "fee and tax bounds and strict integers; PATCH sets them")
def _():
    org = Org()
    ev = org.event()
    path = org.p(f"/events/{ev['id']}/ticket-types")
    for bad in (-1, 100_000_001, "5", 1.5, True):
        expect(call("POST", path, org.owner.token, {"name": "X", "price_cents": 1, "quantity": 1, "fee_cents": bad}),
               400, what=f"fee {bad!r}")
    tt = org.tt(ev["id"], fee=100_000_000)
    assert tt["fee_cents"] == 100_000_000
    for bad in (-1, 2501, "13", 13.0):
        expect(call("PATCH", org.p(f"/events/{ev['id']}"), org.owner.token, {"tax_rate_bps": bad}), 400,
               what=f"tax {bad!r}")
    r = expect(call("PATCH", org.p(f"/events/{ev['id']}"), org.owner.token, {"tax_rate_bps": 2500}), 200)
    assert r["event"]["tax_rate_bps"] == 2500
    r = expect(call("PATCH", org.p(f"/events/{ev['id']}/ticket-types/{tt['id']}"), org.owner.token,
                    {"fee_cents": 0}), 200)
    assert r["ticket_type"]["fee_cents"] == 0
    expect(call("POST", org.p("/events"), org.owner.token,
                {"title": "t", "description": "d", "timezone": "UTC", "starts_at_local": FUTURE_START,
                 "ends_at_local": FUTURE_END, "tax_rate_bps": 2501}), 400, what="create tax 2501")


@case("B01-03", "mixed ticket types, percent promo, fees, per-ticket half-up tax match oracle (ex01)")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    ga = org.tt(ev["id"], "GA", 2500, fee=350)
    vip = org.tt(ev["id"], "VIP", 9999, fee=500)
    org.promo(ev["id"], "MIX15", "percent", 15)
    org.publish(ev["id"])
    buyer = User()
    created = expect(order(buyer, ev["id"], [{"ticket_type_id": ga["id"], "quantity": 2},
                                              {"ticket_type_id": vip["id"], "quantity": 1}], "mix15"), 201)
    expected = oracle.price_order([{"ticket_type": "GA", "quantity": 2}, {"ticket_type": "VIP", "quantity": 1}],
                                  {"GA": {"price_cents": 2500, "fee_cents": 350},
                                   "VIP": {"price_cents": 9999, "fee_cents": 500}}, 1300,
                                  {"discount_type": "percent", "discount_value": 15})
    assert money(created["order"]) == expected.as_api(), (money(created["order"]), expected.as_api())
    paid = pay(buyer, created["order"]["id"])
    assert ticket_money(paid["tickets"]) == oracle_ticket_money(expected), paid["tickets"]
    assert money(paid["order"]) == expected.as_api()
    payments = [e for e in org.ledger()["items"] if e["type"] == "payment"]
    assert [e["amount_cents"] for e in payments] == [15764], payments


@case("B01-04", "tax rounds per ticket, halves up (3 x 5c at 10% = 3c; 25c at 10% = 3c)")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1000)
    five = org.tt(ev["id"], "Five", 5)
    twenty_five = org.tt(ev["id"], "TwentyFive", 25)
    org.publish(ev["id"])
    o1 = expect(order(User(), ev["id"], [{"ticket_type_id": five["id"], "quantity": 3}]), 201)["order"]
    assert (o1["tax_cents"], o1["total_cents"]) == (3, 18), o1
    o2 = expect(order(User(), ev["id"], [{"ticket_type_id": twenty_five["id"], "quantity": 1}]), 201)["order"]
    assert (o2["tax_cents"], o2["total_cents"]) == (3, 28), o2


@case("B01-05", "amount discount capped at price; price 0 + fee is not free (ex03)")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    tt = org.tt(ev["id"], price=1000, fee=200)
    org.promo(ev["id"], "BIGOFF", "amount", 1500)
    org.publish(ev["id"])
    u = User()
    created = expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "BIGOFF"), 201)
    assert money(created["order"]) == {"subtotal_cents": 1000, "discount_cents": 1000, "fees_cents": 200,
                                       "tax_cents": 26, "total_cents": 226}, created["order"]
    assert created["order"]["status"] == "pending"
    pay(u, created["order"]["id"])
    assert_ledger(org, {"gross_cents": 226, "refunded_cents": 0, "net_cents": 226})


@case("B01-06", "free only when total is 0: free order paid at once with no ledger entry; fee-only is pending")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    free = org.tt(ev["id"], "Free", 0)
    fee_only = org.tt(ev["id"], "FeeOnly", 0, fee=100)
    org.publish(ev["id"])
    u = User()
    r = expect(order(u, ev["id"], [{"ticket_type_id": free["id"], "quantity": 2}]), 201)
    assert r["order"]["status"] == "paid" and r["order"]["total_cents"] == 0 and len(r["tickets"]) == 2, r
    assert all((t["price_paid_cents"], t["fee_cents"], t["tax_cents"]) == (0, 0, 0) for t in r["tickets"])
    r2 = expect(order(u, ev["id"], [{"ticket_type_id": fee_only["id"], "quantity": 1}]), 201)
    assert r2["order"]["status"] == "pending" and r2["order"]["total_cents"] == 113, r2["order"]
    assert org.ledger()["items"] == [], "free order must not write a ledger entry"


@case("B01-07", "existing orders keep their prices after price, fee and tax edits")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    tt = org.tt(ev["id"], price=2000, fee=100)
    org.publish(ev["id"])
    u = User()
    created = expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}]), 201)["order"]
    before = money(created)
    assert before["total_cents"] == 2000 + 100 + 273, before  # 2100 * 13% = 273
    expect(call("PATCH", org.p(f"/events/{ev['id']}/ticket-types/{tt['id']}"), org.owner.token,
                {"price_cents": 5000, "fee_cents": 900}), 200)
    expect(call("PATCH", org.p(f"/events/{ev['id']}"), org.owner.token, {"tax_rate_bps": 2000}), 200)
    paid = pay(u, created["id"])
    assert money(paid["order"]) == before, paid["order"]
    assert ticket_money(paid["tickets"]) == [(2000, 100, 273)]
    later = expect(order(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}]), 201)["order"]
    assert later["total_cents"] == 5000 + 900 + 1180, later
    assert_ledger(org, {"gross_cents": 2373})


@case("B01-08", "ordinary refund returns price_paid + tax, keeps fee; summary fees/tax (ex06 first half)")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    tt = org.tt(ev["id"], price=5000, fee=250)
    org.promo(ev["id"], "TEN10", "percent", 10)
    org.publish(ev["id"])
    u = User()
    data = buy(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 2}], "TEN10")
    assert data["order"]["total_cents"] == 10736, data["order"]
    tid = data["tickets"][0]["id"]
    ref = expect(org.refund(data["order"]["id"], [tid]), 201)
    assert ref["refund"]["amount_cents"] == 5118, ref
    assert ref["order"]["status"] == "partially_refunded"
    void = next(t for t in org.order_as_owner(data["order"]["id"])["tickets"] if t["id"] == tid)
    assert void["status"] == "void" and void.get("refunded_cents") == 5118, void
    assert_ledger(org, {"gross_cents": 10736, "refunded_cents": 5118, "net_cents": 5618,
                        "fees_cents": 500, "tax_cents": 618})


@case("B01-09", "event cancellation refunds price + fee + tax per remaining ticket (ex06 second half)")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    tt = org.tt(ev["id"], price=5000, fee=250)
    org.promo(ev["id"], "TEN10", "percent", 10)
    org.publish(ev["id"])
    data = buy(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 2}], "TEN10")
    first, second = (t["id"] for t in data["tickets"])
    expect(org.refund(data["order"]["id"], [first]), 201)
    org.cancel_event(ev["id"])
    tickets = {t["id"]: t for t in org.order_as_owner(data["order"]["id"])["tickets"]}
    assert tickets[second]["status"] == "void" and tickets[second].get("refunded_cents") == 5368, tickets[second]
    assert tickets[first].get("refunded_cents") == 5118, "earlier ordinary refund must not change"
    assert_ledger(org, {"gross_cents": 10736, "refunded_cents": 10486, "net_cents": 250})


@case("B01-10", "AMB-01: after refund + cancellation the first ticket's fee stays retained", interp=True)
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    tt = org.tt(ev["id"], price=5000, fee=250)
    org.publish(ev["id"])
    data = buy(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 2}])
    expect(org.refund(data["order"]["id"], [data["tickets"][0]["id"]]), 201)
    org.cancel_event(ev["id"])
    assert_ledger(org, {"fees_cents": 250, "tax_cents": 0})


@case("B01-11", "checked-in paid ticket refunded in full on cancellation; comp tickets cost 0 (ex07)")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=2500)
    tt = org.tt(ev["id"], price=1999, fee=1)
    org.publish(ev["id"])
    u = User()
    data = buy(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}])
    assert data["order"]["total_cents"] == 2500
    expect(call("POST", org.p(f"/events/{ev['id']}/check-in"), org.owner.token, {"code": data["tickets"][0]["code"]}), 200)
    comp_email = f"{uniq('comp')}@example.com"
    raw, ctype = multipart_csv(f"email,name,ticket_type\n{comp_email},Comp,GA\n")
    imp = expect(call("POST", org.p(f"/events/{ev['id']}/attendees/import"), org.owner.token, raw=raw,
                      content_type=ctype), 200)
    assert imp["imported"] == 1, imp
    comp_user = User(email=comp_email)
    comp = expect(call("GET", "/api/me/tickets", comp_user.token), 200)["items"]
    assert [(t.get("price_paid_cents"), t.get("fee_cents"), t.get("tax_cents")) for t in comp] == [(0, 0, 0)], comp
    org.cancel_event(ev["id"])
    t = org.order_as_owner(data["order"]["id"])["tickets"][0]
    assert t["status"] == "void" and t.get("refunded_cents") == 2500, t
    assert_ledger(org, {"gross_cents": 2500, "refunded_cents": 2500, "net_cents": 0, "fees_cents": 0, "tax_cents": 0})


@case("B01-12", "ledger reconciles with the oracle across mixed buys, refunds and a free order")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=875)
    a = org.tt(ev["id"], "A", 1234, fee=99)
    b = org.tt(ev["id"], "B", 0, fee=0)
    org.publish(ev["id"])
    types = {"A": {"price_cents": 1234, "fee_cents": 99}, "B": {"price_cents": 0, "fee_cents": 0}}
    model = []
    for qty in (1, 2, 3):
        data = buy(User(), ev["id"], [{"ticket_type_id": a["id"], "quantity": qty}])
        o = oracle.price_order([{"ticket_type": "A", "quantity": qty}], types, 875)
        o.status = "paid"
        assert data["order"]["total_cents"] == o.total_cents, (data["order"], o.as_api())
        model.append((data, o))
    buy(User(), ev["id"], [{"ticket_type_id": b["id"], "quantity": 1}])
    data, o = model[2]
    expect(org.refund(data["order"]["id"], [t["id"] for t in data["tickets"][:2]]), 201)
    oracle.ordinary_refund(o, [0, 1])
    data, o = model[0]
    expect(org.refund(data["order"]["id"], [data["tickets"][0]["id"]]), 201)
    oracle.ordinary_refund(o, [0])
    assert_ledger(org, oracle.ledger_summary([m[1] for m in model]))


# =========================================================================== B02 promo codes

@case("B02-01", "create, normalize to upper case, defaults, list paginated")
def _():
    org = Org()
    ev, tt = basic_event(org)
    p = org.promo(ev["id"], "summer-25", "percent", 25)
    assert p["code"] == "SUMMER-25" and p["redemptions"] == 0 and p["active"] is True, p
    assert p.get("max_redemptions") is None and p.get("id") and p.get("created_at", "").endswith("Z"), p
    for i in range(3):
        org.promo(ev["id"], f"code{i}x", "amount", 100 + i)
    page = expect(call("GET", org.p(f"/events/{ev['id']}/promo-codes?limit=2"), org.owner.token), 200)
    assert len(page["items"]) == 2 and page["next_cursor"], page
    assert [x["code"] for x in list_all(org.p(f"/events/{ev['id']}/promo-codes"), org.owner.token)] == \
        ["SUMMER-25", "CODE0X", "CODE1X", "CODE2X"]
    expect(call("GET", org.p(f"/events/{ev['id']}/promo-codes?limit=0"), org.owner.token), 400)
    expect(call("GET", org.p(f"/events/{ev['id']}/promo-codes?cursor=forged"), org.owner.token), 400)


@case("B02-02", "promo field validation")
def _():
    org = Org()
    ev, tt = basic_event(org)
    other_ev, other_tt = basic_event(org)
    path = org.p(f"/events/{ev['id']}/promo-codes")
    good = {"code": "GOOD", "discount_type": "percent", "discount_value": 10}
    bad_bodies = [
        {**good, "code": "abc"}, {**good, "code": "A" * 33}, {**good, "code": "AB_CD"}, {**good, "code": "AB CD"},
        {k: v for k, v in good.items() if k != "code"}, {**good, "discount_type": "bogo"},
        {**good, "discount_value": 0}, {**good, "discount_value": 101}, {**good, "discount_type": "amount", "discount_value": 0},
        {**good, "discount_value": "10"}, {**good, "max_redemptions": 0},
        {**good, "starts_at": "2027-01-02T00:00:00Z", "ends_at": "2027-01-01T00:00:00Z"},
        {**good, "starts_at": "2027-01-01T00:00:00Z", "ends_at": "2027-01-01T00:00:00Z"},
        {**good, "ticket_type_ids": [other_tt["id"]]}, {**good, "active": "yes"},
    ]
    for body in bad_bodies:
        expect(call("POST", path, org.owner.token, body), 400, what=f"promo body {body}")
    org.promo(ev["id"], "A" * 32, "amount", 1)
    org.promo(ev["id"], "ABCD", "percent", 100)


@case("B02-03", "duplicate code within event is 409 promo_code_taken, ignoring case; other event fine")
def _():
    org = Org()
    ev, _tt = basic_event(org)
    ev2, _tt2 = basic_event(org)
    org.promo(ev["id"], "SAVE10")
    expect(call("POST", org.p(f"/events/{ev['id']}/promo-codes"), org.owner.token,
                {"code": "save10", "discount_type": "amount", "discount_value": 5}), 409, "promo_code_taken")
    org.promo(ev2["id"], "save10")


@case("B02-04", "PATCH allows only max_redemptions, ends_at, active")
def _():
    org = Org()
    ev, _tt = basic_event(org)
    p = org.promo(ev["id"], "EDIT1")
    path = org.p(f"/events/{ev['id']}/promo-codes/{p['id']}")
    r = expect(call("PATCH", path, org.owner.token, {"max_redemptions": 7, "ends_at": "2027-08-01T00:00:00Z",
                                                      "active": False}), 200)["promo_code"]
    assert (r["max_redemptions"], r["active"], r["ends_at"]) == (7, False, "2027-08-01T00:00:00Z"), r
    for body in ({"code": "OTHER"}, {"discount_value": 50}, {"discount_type": "amount"}, {"ticket_type_ids": []},
                 {"starts_at": "2027-01-01T00:00:00Z"}):
        expect(call("PATCH", path, org.owner.token, body), 400, what=f"patch {body}")
    expect(call("PATCH", org.p(f"/events/{ev['id']}/promo-codes/{uuid.uuid4().hex}"), org.owner.token,
                {"active": True}), 404)


@case("B02-05", "case-insensitive use and eligible ticket types only (ex04)")
def _():
    org = Org()
    ev = org.event()
    ga = org.tt(ev["id"], "GA", 1000)
    vip = org.tt(ev["id"], "VIP", 999)
    org.promo(ev["id"], "VIPONLY", "percent", 33, ticket_type_ids=[vip["id"]])
    org.publish(ev["id"])
    r = expect(order(User(), ev["id"], [{"ticket_type_id": ga["id"], "quantity": 1},
                                        {"ticket_type_id": vip["id"], "quantity": 2}], "vipOnly"), 201)
    assert money(r["order"]) == {"subtotal_cents": 2998, "discount_cents": 658, "fees_cents": 0,
                                 "tax_cents": 0, "total_cents": 2340}, r["order"]


@case("B02-06", "invalid_promo_code for unknown, inactive, out-of-window, ineligible, other event; same message")
def _():
    org = Org()
    ev = org.event()
    ga = org.tt(ev["id"], "GA", 1000)
    vip = org.tt(ev["id"], "VIP", 2000)
    off = org.promo(ev["id"], "INACTIVE")
    expect(call("PATCH", org.p(f"/events/{ev['id']}/promo-codes/{off['id']}"), org.owner.token, {"active": False}), 200)
    org.promo(ev["id"], "LATER", starts_at="2027-08-01T00:00:00Z")
    org.promo(ev["id"], "VIPONLY", ticket_type_ids=[vip["id"]])
    org.publish(ev["id"])
    ev2, _ = basic_event(org)
    org.promo(ev2["id"], "ELSEWHERE")
    u = User()
    messages = set()
    for code in ("NOSUCH", "INACTIVE", "LATER", "VIPONLY", "ELSEWHERE"):
        r = order(u, ev["id"], [{"ticket_type_id": ga["id"], "quantity": 1}], code)
        expect(r, 400, "invalid_promo_code", what=code)
        messages.add(r.json["error"]["message"])
    assert len(messages) == 1, messages


@case("B02-07", "max_redemptions reached is 409 promo_code_exhausted")
def _():
    org = Org()
    ev, tt = basic_event(org)
    p = org.promo(ev["id"], "ONCE", max_redemptions=1)
    expect(order(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 3}], "ONCE"), 201)
    expect(order(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "ONCE"), 409, "promo_code_exhausted")
    assert org.promo_get(ev["id"], p["id"])["redemptions"] == 1


@case("B02-08", "one redemption per user while first order pending or paid")
def _():
    org = Org()
    ev, tt = basic_event(org)
    org.promo(ev["id"], "PERUSER")
    u = User()
    first = expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "PERUSER"), 201)
    expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "peruser"), 409, "promo_code_already_used")
    pay(u, first["order"]["id"])
    expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "PERUSER"), 409, "promo_code_already_used")
    expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}]), 201, what="no code still allowed")


@case("B02-09", "buyer cancel releases the redemption; refunds never do")
def _():
    org = Org()
    ev, tt = basic_event(org)
    p = org.promo(ev["id"], "RELEASE", max_redemptions=1)
    u = User()
    first = expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "RELEASE"), 201)
    expect(call("POST", f"/api/orders/{first['order']['id']}/cancel", u.token), 200)
    assert org.promo_get(ev["id"], p["id"])["redemptions"] == 0
    data = buy(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "RELEASE")
    assert org.promo_get(ev["id"], p["id"])["redemptions"] == 1
    expect(org.refund(data["order"]["id"], [data["tickets"][0]["id"]]), 201)
    assert org.promo_get(ev["id"], p["id"])["redemptions"] == 1, "refund must not release"
    expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "RELEASE"), 409, "promo_code_already_used")
    expect(order(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "RELEASE"), 409, "promo_code_exhausted")
    expect(call("PATCH", org.p(f"/events/{ev['id']}/promo-codes/{p['id']}"), org.owner.token,
                {"max_redemptions": 1}), 200, what="equal to used is allowed")


@case("B02-10", "expiry releases the redemption (needs short hold)")
def _():
    need_hold()
    org = Org()
    ev, tt = basic_event(org)
    p = org.promo(ev["id"], "EXPIRE", max_redemptions=1)
    u = User()
    first = expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "EXPIRE"), 201)
    time.sleep(HOLD + 1)
    expect(call("POST", f"/api/orders/{first['order']['id']}/pay", u.token, {"card_number": OK_CARD}), 409,
           "invalid_order_state")
    wait_for(lambda: org.promo_get(ev["id"], p["id"])["redemptions"] == 0, 30, "redemption release on expiry")
    expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "EXPIRE"), 201)


@case("B02-11", "lowering max_redemptions below used is 409 max_redemptions_below_used")
def _():
    org = Org()
    ev, tt = basic_event(org)
    p = org.promo(ev["id"], "LOWER")
    for _i in range(2):
        expect(order(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "LOWER"), 201)
    path = org.p(f"/events/{ev['id']}/promo-codes/{p['id']}")
    expect(call("PATCH", path, org.owner.token, {"max_redemptions": 1}), 409, "max_redemptions_below_used")
    expect(call("PATCH", path, org.owner.token, {"max_redemptions": 2}), 200)


@case("B02-12", "promo code is part of the idempotent body; replay does not redeem again")
def _():
    org = Org()
    ev, tt = basic_event(org)
    p = org.promo(ev["id"], "IDEM")
    org.promo(ev["id"], "IDEM2")
    u = User()
    items = [{"ticket_type_id": tt["id"], "quantity": 1}]
    first = order(u, ev["id"], items, "IDEM", key="k-promo")
    expect(first, 201)
    replay = order(u, ev["id"], items, "IDEM", key="k-promo")
    assert replay.status == 201 and replay.json["order"]["id"] == first.json["order"]["id"], replay
    assert org.promo_get(ev["id"], p["id"])["redemptions"] == 1
    expect(order(u, ev["id"], items, "IDEM2", key="k-promo"), 409, "idempotency_conflict")
    expect(order(u, ev["id"], items, None, key="k-promo"), 409, "idempotency_conflict")
    plain = order(u, ev["id"], items, None, key="k-plain")
    expect(plain, 201)
    expect(order(u, ev["id"], items, "IDEM2", key="k-plain"), 409, "idempotency_conflict")


@case("B02-13", "AMB-04: same key with the code in different case replays", interp=True)
def _():
    org = Org()
    ev, tt = basic_event(org)
    org.promo(ev["id"], "CASEKEY")
    u = User()
    items = [{"ticket_type_id": tt["id"], "quantity": 1}]
    first = expect(order(u, ev["id"], items, "CASEKEY", key="k-case"), 201)
    again = order(u, ev["id"], items, "casekey", key="k-case")
    assert again.status == 201 and again.json["order"]["id"] == first["order"]["id"], again


@case("B02-14", "concurrency: 20 users race a 5-use code -> exactly 5 redemptions")
def _():
    org = Org()
    ev, tt = basic_event(org, quantity=1000)
    p = org.promo(ev["id"], "RACE5", max_redemptions=5)
    users = [User() for _ in range(20)]
    res = concurrently([lambda u=u: order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "RACE5")
                        for u in users])
    no_5xx(res)
    assert sum(r.status == 201 for r in res) == 5, [r.status for r in res]
    assert all(r.code == "promo_code_exhausted" for r in res if r.status != 201), res
    assert org.promo_get(ev["id"], p["id"])["redemptions"] == 5


@case("B02-15", "concurrency: one user, 10 different keys, same code -> exactly one order")
def _():
    org = Org()
    ev, tt = basic_event(org, quantity=1000)
    p = org.promo(ev["id"], "SOLO")
    u = User()
    res = concurrently([lambda: order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "SOLO")
                        for _ in range(10)])
    no_5xx(res)
    assert sum(r.status == 201 for r in res) == 1, [r.status for r in res]
    assert all(r.code == "promo_code_already_used" for r in res if r.status != 201), res
    assert org.promo_get(ev["id"], p["id"])["redemptions"] == 1


@case("B02-16", "promo routes: 401 unauthenticated, 404 non-member, 404 staff outside their teams")
def _():
    org = Org()
    ev, _tt = basic_event(org)
    path = org.p(f"/events/{ev['id']}/promo-codes")
    expect(call("GET", path), 401, "unauthenticated")
    expect(call("GET", path, User().token), 404, "not_found")
    staff = User()
    expect(call("POST", org.p("/members"), org.owner.token, {"email": staff.email, "role": "staff"}), 201)
    t1 = expect(call("POST", org.p("/teams"), org.owner.token, {"name": "T1"}), 201)["team"]
    t2 = expect(call("POST", org.p("/teams"), org.owner.token, {"name": "T2"}), 201)["team"]
    expect(call("POST", org.p(f"/teams/{t1['id']}/members"), org.owner.token, {"user_id": staff.id, "role": "member"}), 201)
    covered = org.event(team_id=t1["id"])
    hidden = org.event(team_id=t2["id"])
    expect(call("GET", org.p(f"/events/{hidden['id']}/promo-codes"), staff.token), 404, "not_found")
    expect(call("POST", org.p(f"/events/{hidden['id']}/promo-codes"), staff.token,
                {"code": "NOPE", "discount_type": "percent", "discount_value": 5}), 404, "not_found")
    org.promo(covered["id"], "STAFFOK", token=staff.token)
    expect(call("GET", path, staff.token), 200, what="unassigned event is covered")


@case("B02-17", "waitlist promotion never uses a promo code")
def _():
    org = Org()
    ev, tt = basic_event(org, price=1000, quantity=1)
    org.promo(ev["id"], "WL50", "percent", 50)
    buyer, waiter = User(), User()
    data = buy(buyer, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "WL50")
    assert data["order"]["total_cents"] == 500
    expect(call("POST", f"/api/events/{ev['id']}/ticket-types/{tt['id']}/waitlist", waiter.token), 201)
    expect(org.refund(data["order"]["id"], [data["tickets"][0]["id"]]), 201)
    promoted = [o for o in expect(call("GET", "/api/me/orders", waiter.token), 200)["items"] if o["status"] == "pending"]
    assert len(promoted) == 1 and promoted[0]["total_cents"] == 1000 and promoted[0].get("discount_cents") == 0, promoted


# =========================================================================== B03 reserved seats

@case("B03-01", "seated ticket type: quantity = seats, seated flag, remaining")
def _():
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 5000, seats=["A1", "A2", "BAL-3"])
    ga = org.tt(ev["id"], "GA", 1000, quantity=7)
    assert (st["seated"], st["quantity"], st["remaining"]) == (True, 3, 3), st
    assert (ga["seated"], ga["remaining"]) == (False, 7), ga


@case("B03-02", "seated validation: both/neither, labels, duplicates, size limits")
def _():
    org = Org()
    ev = org.event()
    path = org.p(f"/events/{ev['id']}/ticket-types")
    base = {"name": "S", "price_cents": 100}
    for body in ({**base, "seats": ["A1"], "quantity": 1}, base, {**base, "seats": []},
                 {**base, "seats": ["A" * 11]}, {**base, "seats": ["A_1"]}, {**base, "seats": [""]},
                 {**base, "seats": ["A1", "A1"]}, {**base, "seats": [f"S{i}" for i in range(5001)]},
                 {**base, "seats": "A1"}, {**base, "seats": [1]}):
        expect(call("POST", path, org.owner.token, body), 400, what=f"seats {str(body)[:80]}")
    big = org.tt(ev["id"], "Big", 100, seats=[f"S{i}" for i in range(5000)])
    assert big["quantity"] == 5000
    org.tt(ev["id"], "Ten", 100, seats=["A" * 10])


@case("B03-03", "PATCH seats or quantity on a seated type is 400; price edit allowed")
def _():
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 5000, seats=["A1", "A2"])
    path = org.p(f"/events/{ev['id']}/ticket-types/{st['id']}")
    expect(call("PATCH", path, org.owner.token, {"seats": ["A1"]}), 400)
    expect(call("PATCH", path, org.owner.token, {"quantity": 5}), 400)
    expect(call("PATCH", path, org.owner.token, {"price_cents": 6000}), 200)


@case("B03-04", "seat map: creation order, statuses, default 50, max 100, cursor and errors; drafts 404")
def _():
    org = Org()
    ev = org.event()
    labels = [f"{row}{n}" for row in "CBA" for n in range(40, 0, -1)]  # 120, deliberately not sorted
    st = org.tt(ev["id"], "Seats", 1000, seats=labels)
    path = f"/api/events/{ev['id']}/ticket-types/{st['id']}/seats"
    expect(call("GET", path), 404, "not_found")
    org.publish(ev["id"])
    first = expect(call("GET", path), 200)
    assert len(first["items"]) == 50 and first["next_cursor"], len(first["items"])
    assert all(set(i) >= {"label", "status"} and i["status"] == "available" for i in first["items"])
    assert len(expect(call("GET", path + "?limit=1000"), 200)["items"]) == 100
    assert [i["label"] for i in list_all(path)] == labels
    expect(call("GET", path + "?limit=0"), 400)
    expect(call("GET", path + "?cursor=forged"), 400)
    expect(call("GET", f"/api/events/{ev['id']}/ticket-types/{uuid.uuid4().hex}/seats"), 404)


@case("B03-05", "buy seats ignoring case; ticket keeps created label; held then sold; remaining")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    st = org.tt(ev["id"], "Seats", 7500, seats=["A1", "A2", "BAL-3"], fee=300)
    org.publish(ev["id"])
    u = User()
    created = expect(order(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["a1", "bal-3"]}]), 201)
    assert seat_map(ev["id"], st["id"]) == {"A1": "held", "A2": "available", "BAL-3": "held"}
    pub = expect(call("GET", f"/api/events/{ev['id']}"), 200)["ticket_types"][0]
    assert pub["remaining"] == 1 and pub["seated"] is True, pub
    paid = pay(u, created["order"]["id"])
    assert sorted(t["seat"] for t in paid["tickets"]) == ["A1", "BAL-3"], paid["tickets"]
    assert seat_map(ev["id"], st["id"]) == {"A1": "sold", "A2": "available", "BAL-3": "sold"}


@case("B03-06", "seat order validation and max_per_order counts seats")
def _():
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 100, seats=["A1", "A2", "A3"], max_per_order=2)
    ga = org.tt(ev["id"], "GA", 100)
    org.publish(ev["id"])
    u = User()
    for items in ([{"ticket_type_id": st["id"], "quantity": 1}],
                  [{"ticket_type_id": ga["id"], "seats": ["A1"]}],
                  [{"ticket_type_id": st["id"], "seats": ["Z9"]}],
                  [{"ticket_type_id": st["id"], "seats": ["A1", "a1"]}],
                  [{"ticket_type_id": st["id"], "seats": ["A1"]}, {"ticket_type_id": st["id"], "seats": ["A1"]}],
                  [{"ticket_type_id": st["id"], "seats": []}],
                  [{"ticket_type_id": st["id"], "seats": ["A1"], "quantity": 1}]):
        expect(order(u, ev["id"], items), 400, what=f"items {items}")
    expect(order(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1", "A2", "A3"]}]), 400, "max_per_order_exceeded")
    assert set(seat_map(ev["id"], st["id"]).values()) == {"available"}


@case("B03-07", "any unavailable seat -> 409 seat_unavailable and nothing held")
def _():
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 100, seats=["A1", "A2", "A3"])
    org.publish(ev["id"])
    expect(order(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1"]}]), 201)
    expect(order(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["A2", "A1"]}]), 409, "seat_unavailable")
    assert seat_map(ev["id"], st["id"]) == {"A1": "held", "A2": "available", "A3": "available"}


@case("B03-08", "mixed seated + unseated order: seat labels and seat null (ex08 prices)")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    st = org.tt(ev["id"], "Seat", 7500, seats=["A1", "A2"], fee=300)
    ga = org.tt(ev["id"], "GA", 2000)
    org.promo(ev["id"], "SEATOFF", "amount", 1000, ticket_type_ids=[st["id"]])
    org.publish(ev["id"])
    data = buy(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1", "A2"]},
                                  {"ticket_type_id": ga["id"], "quantity": 1}], "SEATOFF")
    assert money(data["order"]) == {"subtotal_cents": 17000, "discount_cents": 2000, "fees_cents": 600,
                                    "tax_cents": 2028, "total_cents": 17628}, data["order"]
    assert sorted((t["seat"] or "") for t in data["tickets"]) == ["", "A1", "A2"]
    assert all("seat" in t for t in data["tickets"]), "unseated tickets must carry seat: null"


@case("B03-09", "seat freed by cancel and by refund becomes available again")
def _():
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 100, seats=["A1", "A2"])
    org.publish(ev["id"])
    u = User()
    held = expect(order(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1"]}]), 201)
    expect(call("POST", f"/api/orders/{held['order']['id']}/cancel", u.token), 200)
    data = buy(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1", "A2"]}])
    a2 = next(t for t in data["tickets"] if t["seat"] == "A2")
    expect(org.refund(data["order"]["id"], [a2["id"]]), 201)
    assert seat_map(ev["id"], st["id"]) == {"A1": "sold", "A2": "available"}
    expect(order(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["a2"]}]), 201)


@case("B03-10", "seat freed by expiry becomes available (needs short hold)")
def _():
    need_hold()
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 100, seats=["A1"])
    org.publish(ev["id"])
    expect(order(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1"]}]), 201)
    wait_for(lambda: seat_map(ev["id"], st["id"])["A1"] == "available", HOLD + 30, "seat release on expiry")


@case("B03-11", "concurrency: 20 overlapping seat requests -> no seat held twice, no 5xx")
def _():
    org = Org()
    ev = org.event()
    labels = [f"S{i}" for i in range(1, 11)]
    st = org.tt(ev["id"], "Seats", 100, seats=labels)
    org.publish(ev["id"])
    users = [User() for _ in range(20)]
    asks = [[labels[i % 10], labels[(i + 1) % 10]] for i in range(20)]
    res = concurrently([lambda u=u, s=s: order(u, ev["id"], [{"ticket_type_id": st["id"], "seats": s}])
                        for u, s in zip(users, asks)])
    no_5xx(res)
    assert all(r.status in (201, 409) for r in res), [r.status for r in res]
    assert all(r.code == "seat_unavailable" for r in res if r.status == 409)
    won = [set(s) for r, s in zip(res, asks) if r.status == 201]
    taken = [seat for s in won for seat in s]
    assert len(taken) == len(set(taken)), f"seat sold twice: {taken}"
    held = {k for k, v in seat_map(ev["id"], st["id"]).items() if v == "held"}
    assert held == set(taken), (held, taken)
    tt_now = next(t for t in expect(call("GET", f"/api/events/{ev['id']}"), 200)["ticket_types"] if t["id"] == st["id"])
    assert tt_now["remaining"] == 10 - len(taken)


@case("B03-12", "waitlist: freed seat promotes first in line as pending order for that seat")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1000)
    st = org.tt(ev["id"], "Seats", 2000, seats=["A1", "A2"], fee=100)
    org.publish(ev["id"])
    buyer, waiter = User(), User()
    data = buy(buyer, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1", "A2"]}])
    expect(call("POST", f"/api/events/{ev['id']}/ticket-types/{st['id']}/waitlist", waiter.token), 201)
    a1 = next(t for t in data["tickets"] if t["seat"] == "A1")
    expect(org.refund(data["order"]["id"], [a1["id"]]), 201)
    assert seat_map(ev["id"], st["id"])["A1"] == "held"
    pending = [o for o in expect(call("GET", "/api/me/orders", waiter.token), 200)["items"] if o["status"] == "pending"]
    assert len(pending) == 1 and pending[0]["total_cents"] == 2000 + 100 + 210, pending
    paid = pay(waiter, pending[0]["id"])
    assert [t["seat"] for t in paid["tickets"]] == ["A1"], paid["tickets"]
    assert seat_map(ev["id"], st["id"]) == {"A1": "sold", "A2": "sold"}


@case("B03-13", "AMB-03: free seated waitlist promotion gives the freed seat; either documented branch, no ledger entry",
      interp=True)
def _():
    # Spec tension: base waitlist "price 0 -> paid" vs B §3 "pending order for that seat". Codex D22 chose
    # pending at total 0, payable with the success card, writing no payment entry. Both branches must end
    # with the waiter holding seat A1 and no payment ledger entry.
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 0, seats=["A1"])
    org.publish(ev["id"])
    buyer, waiter = User(), User()
    data = buy(buyer, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1"]}])
    expect(call("POST", f"/api/events/{ev['id']}/ticket-types/{st['id']}/waitlist", waiter.token), 201)
    expect(org.refund(data["order"]["id"], [data["tickets"][0]["id"]]), 201)
    orders = expect(call("GET", "/api/me/orders", waiter.token), 200)["items"]
    assert len(orders) == 1 and orders[0]["total_cents"] == 0, orders
    if orders[0]["status"] == "pending":
        assert seat_map(ev["id"], st["id"]) == {"A1": "held"}
        pay(waiter, orders[0]["id"])
    tickets = expect(call("GET", "/api/me/tickets", waiter.token), 200)["items"]
    assert [t["seat"] for t in tickets] == ["A1"] and seat_map(ev["id"], st["id"]) == {"A1": "sold"}, tickets
    assert [e for e in org.ledger()["items"] if e["type"] == "payment"] == [], "zero-total order wrote a payment"


@case("B03-14", "idempotency: seat order in a line does not change the body")
def _():
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 100, seats=["A1", "A2", "A3"])
    org.publish(ev["id"])
    u = User()
    a = expect(order(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1", "A2"]}], key="seat-key"), 201)
    b = order(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A2", "A1"]}], key="seat-key")
    assert b.status == 201 and b.json["order"]["id"] == a["order"]["id"], b
    expect(order(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1", "A3"]}], key="seat-key"), 409,
           "idempotency_conflict")


@case("B03-15", "check-in, attendees and CSV export show seat; export seat column after ticket_type")
def _():
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seats", 100, seats=["R1-7"])
    org.publish(ev["id"])
    data = buy(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["r1-7"]}])
    ci = expect(call("POST", org.p(f"/events/{ev['id']}/check-in"), org.owner.token, {"code": data["tickets"][0]["code"]}), 200)
    assert ci["ticket"].get("seat") == "R1-7", ci
    att = list_all(org.p(f"/events/{ev['id']}/attendees"), org.owner.token)
    assert [a.get("seat") for a in att] == ["R1-7"], att
    csv = call("GET", org.p(f"/events/{ev['id']}/attendees.csv"), org.owner.token)
    assert csv.status == 200 and csv.headers.get("Content-Type", "").startswith("text/csv"), csv
    lines = csv.text.replace("\r\n", "\n").strip().split("\n")
    assert lines[0] == "ticket_id,email,name,ticket_type,seat,status,checked_in_at", lines[0]
    assert ",R1-7,checked_in," in lines[1], lines[1]


@case("B03-16", "CSV import: seated rows are errors, valid unseated rows still imported")
def _():
    org = Org()
    ev = org.event()
    org.tt(ev["id"], "Seats", 100, seats=["A1"])
    org.tt(ev["id"], "GA", 100)
    raw, ctype = multipart_csv("email,name,ticket_type\n"
                               f"{uniq('i')}@example.com,One,Seats\n{uniq('i')}@example.com,Two,GA\n")
    r = expect(call("POST", org.p(f"/events/{ev['id']}/attendees/import"), org.owner.token, raw=raw, content_type=ctype), 200)
    assert r["imported"] == 1 and [e["row"] for e in r["errors"]] == [1], r


# =========================================================================== B04 transfers

def transfer(user, ticket_id, to_email):
    return call("POST", f"/api/tickets/{ticket_id}/transfer", user.token, {"to_email": to_email})


def bought_ticket(seats=False, tax=1300, fee=250, price=4000, quantity=1, org=None):
    org = org or Org()
    ev = org.event(tax_rate_bps=tax)
    if seats:
        tt = org.tt(ev["id"], "Seats", price, seats=[f"A{i}" for i in range(1, quantity + 1)], fee=fee)
        items = [{"ticket_type_id": tt["id"], "seats": [f"A{i}" for i in range(1, quantity + 1)]}]
    else:
        tt = org.tt(ev["id"], "GA", price, fee=fee, quantity=100)
        items = [{"ticket_type_id": tt["id"], "quantity": quantity}]
    org.publish(ev["id"])
    buyer = User()
    data = buy(buyer, ev["id"], items)
    return org, ev, tt, buyer, data


@case("B04-01", "GET /api/tickets/{id}: current holder only")
def _():
    org, ev, tt, buyer, data = bought_ticket()
    tid = data["tickets"][0]["id"]
    t = expect(call("GET", f"/api/tickets/{tid}", buyer.token), 200)["ticket"]
    assert t["id"] == tid and t.get("code") and t.get("transfer_count") == 0, t
    expect(call("GET", f"/api/tickets/{tid}", User().token), 404, "not_found")
    expect(call("GET", f"/api/tickets/{tid}"), 401, "unauthenticated")
    expect(call("GET", f"/api/tickets/{uuid.uuid4().hex}", buyer.token), 404)


@case("B04-02", "transfer to a registered user: holder, new code, count, seat and money kept, lists")
def _():
    org, ev, tt, buyer, data = bought_ticket(seats=True)
    before = data["tickets"][0]
    recipient = User()
    t = expect(transfer(buyer, before["id"], recipient.email.upper()), 200)["ticket"]
    assert t["id"] == before["id"] and t["holder_email"].lower() == recipient.email, t
    # B §4: after a transfer only the new holder and org owners/staff may see the new code; the caller
    # of the transfer is the previous holder, so the response must not carry the new code.
    assert not t.get("code") and t["transfer_count"] == 1, f"transfer response must not expose the new code: {t}"
    assert t["seat"] == before["seat"] == "A1" and t["order"] == before["order"], t
    assert ticket_money([t]) == ticket_money([before]) == [(4000, 250, 553)], t  # 4250 * 13% = 552.5 -> 553
    expect(call("GET", f"/api/tickets/{t['id']}", buyer.token), 404)
    mine = expect(call("GET", f"/api/tickets/{t['id']}", recipient.token), 200)["ticket"]
    assert mine.get("code") and mine["code"] != before["code"], mine
    assert [x["id"] for x in expect(call("GET", "/api/me/tickets", recipient.token), 200)["items"]] == [t["id"]]
    assert expect(call("GET", "/api/me/tickets", buyer.token), 200)["items"] == []


@case("B04-03", "transfer to an unregistered email; that person sees it after registering")
def _():
    org, ev, tt, buyer, data = bought_ticket()
    email = f"{uniq('later')}@example.com"
    expect(transfer(buyer, data["tickets"][0]["id"], email), 200)
    later = User(email=email)
    assert [x["id"] for x in expect(call("GET", "/api/me/tickets", later.token), 200)["items"]] == [data["tickets"][0]["id"]]


@case("B04-04", "to_email validation: invalid, missing, same as holder ignoring case")
def _():
    org, ev, tt, buyer, data = bought_ticket()
    tid = data["tickets"][0]["id"]
    for body in ({"to_email": "not-an-email"}, {}, {"to_email": 5}, {"to_email": ""},
                 {"to_email": buyer.email.upper()}):
        expect(call("POST", f"/api/tickets/{tid}/transfer", buyer.token, body), 400, what=str(body))
    expect(transfer(User(), tid, f"{uniq('x')}@example.com"), 404, "not_found")


@case("B04-05", "at most 3 transfers; 4th is 409 transfer_limit_reached")
def _():
    org, ev, tt, buyer, data = bought_ticket()
    tid = data["tickets"][0]["id"]
    holder = buyer
    for n in range(3):
        nxt = User()
        t = expect(transfer(holder, tid, nxt.email), 200)["ticket"]
        assert t["transfer_count"] == n + 1
        holder = nxt
    expect(transfer(holder, tid, f"{uniq('x')}@example.com"), 409, "transfer_limit_reached")


@case("B04-06", "void -> 409 ticket_void; checked in -> 409 ticket_checked_in")
def _():
    org, ev, tt, buyer, data = bought_ticket(quantity=2)
    t1, t2 = data["tickets"]
    expect(org.refund(data["order"]["id"], [t1["id"]]), 201)
    expect(transfer(buyer, t1["id"], f"{uniq('x')}@example.com"), 409, "ticket_void")
    expect(call("POST", org.p(f"/events/{ev['id']}/check-in"), org.owner.token, {"code": t2["code"]}), 200)
    expect(transfer(buyer, t2["id"], f"{uniq('x')}@example.com"), 409, "ticket_checked_in")


@case("B04-07", "transfer closed once the event has started -> 409 transfer_closed")
def _():
    org, ev, tt, buyer, data = bought_ticket()
    expect(call("PATCH", org.p(f"/events/{ev['id']}"), org.owner.token,
                {"starts_at_local": "2026-01-01T10:00", "ends_at_local": "2027-12-31T10:00"}), 200,
           what="move start into the past")
    expect(transfer(buyer, data["tickets"][0]["id"], f"{uniq('x')}@example.com"), 409, "transfer_closed")


@case("B04-08", "old code stops working (check-in 404); new code checks in")
def _():
    org, ev, tt, buyer, data = bought_ticket()
    old = data["tickets"][0]["code"]
    recipient = User()
    expect(transfer(buyer, data["tickets"][0]["id"], recipient.email), 200)
    new = expect(call("GET", f"/api/tickets/{data['tickets'][0]['id']}", recipient.token), 200)["ticket"]["code"]
    assert new and new != old
    expect(call("POST", org.p(f"/events/{ev['id']}/check-in"), org.owner.token, {"code": old}), 404, "not_found")
    ci = expect(call("POST", org.p(f"/events/{ev['id']}/check-in"), org.owner.token, {"code": new}), 200)
    assert ci["ticket"]["status"] == "checked_in"


@case("B04-09", "buyer still sees all order tickets, without code for transferred ones; owner sees code")
def _():
    org, ev, tt, buyer, data = bought_ticket(quantity=2)
    moved, kept = data["tickets"]
    recipient = User()
    expect(transfer(buyer, moved["id"], recipient.email), 200)
    view = expect(call("GET", f"/api/orders/{data['order']['id']}", buyer.token), 200)
    by_id = {t["id"]: t for t in view["tickets"]}
    assert set(by_id) == {moved["id"], kept["id"]}
    assert not by_id[moved["id"]].get("code") and by_id[moved["id"]]["holder_email"] == recipient.email, by_id[moved["id"]]
    assert by_id[kept["id"]].get("code") == kept["code"]
    mine = expect(call("GET", "/api/me/orders", buyer.token), 200)["items"]
    tickets = {t["id"]: t for t in mine[0].get("tickets", [])}
    assert set(tickets) == {moved["id"], kept["id"]}, f"GET /api/me/orders must list tickets: {mine[0]}"
    assert not tickets[moved["id"]].get("code"), tickets[moved["id"]]
    owner_view = {t["id"]: t for t in org.order_as_owner(data["order"]["id"])["tickets"]}
    assert owner_view[moved["id"]].get("code"), "org owners may see the new code"


@case("B04-10", "attendee list and CSV export show the current holder")
def _():
    org, ev, tt, buyer, data = bought_ticket()
    to = f"{uniq('holder')}@example.com"
    expect(transfer(buyer, data["tickets"][0]["id"], to), 200)
    att = list_all(org.p(f"/events/{ev['id']}/attendees"), org.owner.token)
    blob = json.dumps(att)
    assert to in blob and buyer.email not in blob, att
    csv = call("GET", org.p(f"/events/{ev['id']}/attendees.csv"), org.owner.token).text
    assert to in csv and buyer.email not in csv, csv
    found = list_all(org.p(f"/events/{ev['id']}/attendees?q={to.split('@')[0]}"), org.owner.token)
    assert len(found) == 1, found


@case("B04-11", "refund after transfer: buyer's order, price_paid + tax, void for new holder")
def _():
    org, ev, tt, buyer, data = bought_ticket(seats=True)
    recipient = User()
    tid = data["tickets"][0]["id"]
    expect(transfer(buyer, tid, recipient.email), 200)
    ref = expect(org.refund(data["order"]["id"], [tid]), 201)
    assert ref["refund"]["amount_cents"] == 4000 + 553 and ref["order"]["status"] == "refunded", ref
    t = expect(call("GET", f"/api/tickets/{tid}", recipient.token), 200)["ticket"]
    assert t["status"] == "void" and t.get("refunded_cents") == 4553, t
    assert seat_map(ev["id"], tt["id"]) == {"A1": "available"}
    assert_ledger(org, {"gross_cents": 4803, "refunded_cents": 4553, "net_cents": 250})


@case("B04-12", "race: transfer vs check-in with the old code, exactly one wins (x5)")
def _():
    org, ev, tt, buyer, data = bought_ticket(quantity=5)
    for t in data["tickets"]:
        to = User()
        tr, ci = concurrently([lambda t=t, to=to: transfer(buyer, t["id"], to.email),
                               lambda t=t: call("POST", org.p(f"/events/{ev['id']}/check-in"), org.owner.token,
                                                {"code": t["code"]})])
        if tr.status == 200:
            expect(ci, 404, "not_found", what="check-in after transfer won")
        else:
            expect(tr, 409, "ticket_checked_in", what="transfer after check-in won")
            expect(ci, 200)


@case("B04-13", "race: transfer vs refund, exactly one order of events (x5)")
def _():
    org, ev, tt, buyer, data = bought_ticket(quantity=5)
    for t in data["tickets"]:
        to = User()
        tr, rf = concurrently([lambda t=t, to=to: transfer(buyer, t["id"], to.email),
                               lambda t=t: org.refund(data["order"]["id"], [t["id"]])])
        expect(rf, 201, what="refund always succeeds")
        assert tr.status == 200 or (tr.status == 409 and tr.code == "ticket_void"), tr
    assert_ledger(org, {"refunded_cents": 5 * (4000 + 553)})


@case("B04-14", "race: two transfers of one ticket, one 200 and one 404 (x5)")
def _():
    org, ev, tt, buyer, data = bought_ticket(quantity=5)
    for t in data["tickets"]:
        res = concurrently([lambda t=t: transfer(buyer, t["id"], f"{uniq('r')}@example.com") for _ in range(2)])
        assert sorted(r.status for r in res) == [200, 404], res
        loser = next(r for r in res if r.status == 404)
        assert loser.code == "not_found", loser
        winner = next(r for r in res if r.status == 200).json["ticket"]
        assert winner["transfer_count"] == 1, winner
        expect(call("GET", f"/api/tickets/{t['id']}", buyer.token), 404, "not_found")


@case("B04-15", "ticket.transferred delivery is recorded for a subscribed webhook (history evidence)", interp=True)
def _():
    org, ev, tt, buyer, data = bought_ticket()
    wh = expect(call("POST", org.p("/webhooks"), org.owner.token,
                     {"url": f"https://a14-{RUN}.invalid/hook", "events": ["ticket.transferred"]}), 201)["webhook"]
    expect(transfer(buyer, data["tickets"][0]["id"], f"{uniq('w')}@example.com"), 200)
    wait_for(lambda: expect(call("GET", org.p(f"/webhooks/{wh['id']}/deliveries"), org.owner.token), 200)["items"],
             20, "delivery attempt")


@case("B04-16", "ticket.transferred body: ticket without code, from_email, to_email, valid signature")
def _():
    bind, url = os.environ.get("A14_RECEIVER_BIND"), os.environ.get("A14_RECEIVER_URL")
    if not bind or not url:
        raise Skip("set A14_RECEIVER_BIND and A14_RECEIVER_URL (host in WEBHOOK_ALLOWED_HOSTS)")
    import hashlib
    import hmac
    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.headers, self.rfile.read(int(self.headers.get("Content-Length", 0)))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    host, port = bind.rsplit(":", 1)
    server = HTTPServer((host, int(port)), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        org, ev, tt, buyer, data = bought_ticket()
        created = expect(call("POST", org.p("/webhooks"), org.owner.token, {"url": url, "events": ["ticket.transferred"]}), 201)
        recipient = User()
        to = recipient.email
        expect(transfer(buyer, data["tickets"][0]["id"], to), 200)
        new_code = expect(call("GET", f"/api/tickets/{data['tickets'][0]['id']}", recipient.token), 200)["ticket"]["code"]
        wait_for(lambda: got, 20, "webhook body")
        headers, raw = got[0]
        body = json.loads(raw)
        assert body["type"] == "ticket.transferred" and body["data"]["to_email"] == to, body
        assert body["data"]["from_email"] == buyer.email and "code" not in body["data"]["ticket"], body
        assert data["tickets"][0]["code"].encode() not in raw and new_code.encode() not in raw
        ts = headers.get("X-Gatehouse-Timestamp")
        mac = hmac.new(created["secret"].encode(), ts.encode() + b"." + raw, hashlib.sha256).hexdigest()
        assert headers.get("X-Gatehouse-Signature") == f"sha256={mac}"
    finally:
        server.shutdown()


# =========================================================================== combined scenarios

@case("S1", "seat + percent promo + fee + tax -> pay -> ordinary refund; seat freed; ledger")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    st = org.tt(ev["id"], "Seat", 8000, seats=["A1", "A2"], fee=400)
    org.promo(ev["id"], "S1PCT", "percent", 25)
    org.publish(ev["id"])
    data = buy(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1", "A2"]}], "s1pct")
    # per seat: d=2000 paid=6000 fee=400 tax=(6400*0.13)=832 -> 7232; order 14464
    assert money(data["order"]) == {"subtotal_cents": 16000, "discount_cents": 4000, "fees_cents": 800,
                                    "tax_cents": 1664, "total_cents": 14464}, data["order"]
    a1 = next(t for t in data["tickets"] if t["seat"] == "A1")
    assert expect(org.refund(data["order"]["id"], [a1["id"]]), 201)["refund"]["amount_cents"] == 6832
    assert seat_map(ev["id"], st["id"]) == {"A1": "available", "A2": "sold"}
    assert_ledger(org, {"gross_cents": 14464, "refunded_cents": 6832, "net_cents": 7632,
                        "fees_cents": 800, "tax_cents": 832})


@case("S2", "seat + promo hold expires -> redemption released -> waitlister promoted for that seat")
def _():
    need_hold()
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seat", 1000, seats=["A1"])
    p = org.promo(ev["id"], "S2HALF", "percent", 50, max_redemptions=1)
    org.publish(ev["id"])
    holder, waiter = User(), User()
    expect(order(holder, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1"]}], "S2HALF"), 201)
    expect(call("POST", f"/api/events/{ev['id']}/ticket-types/{st['id']}/waitlist", waiter.token), 201)
    wait_for(lambda: [o for o in expect(call("GET", "/api/me/orders", waiter.token), 200)["items"]
                      if o["status"] == "pending"], HOLD + 30, "promotion after expiry")
    assert org.promo_get(ev["id"], p["id"])["redemptions"] == 0
    assert seat_map(ev["id"], st["id"]) == {"A1": "held"}
    promoted = [o for o in expect(call("GET", "/api/me/orders", waiter.token), 200)["items"] if o["status"] == "pending"][0]
    assert promoted["total_cents"] == 1000 and promoted.get("discount_cents") == 0
    assert [t["seat"] for t in pay(waiter, promoted["id"])["tickets"]] == ["A1"]


@case("S3", "discounted seat -> pay -> transfer -> attendee report -> refund to buyer")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=500)
    st = org.tt(ev["id"], "Seat", 3000, seats=["B7"], fee=150)
    org.promo(ev["id"], "S3AMT", "amount", 500)
    org.publish(ev["id"])
    buyer, friend = User(), User()
    data = buy(buyer, ev["id"], [{"ticket_type_id": st["id"], "seats": ["B7"]}], "S3AMT")
    # paid 2500 fee 150 tax (2650*5%)=132.5 -> 133; total 2783
    assert data["order"]["total_cents"] == 2783, data["order"]
    tid = data["tickets"][0]["id"]
    expect(transfer(buyer, tid, friend.email), 200)
    att = list_all(org.p(f"/events/{ev['id']}/attendees"), org.owner.token)
    assert friend.email in json.dumps(att) and att[0].get("seat") == "B7", att
    ref = expect(org.refund(data["order"]["id"], [tid]), 201)
    assert ref["refund"]["amount_cents"] == 2633, ref
    assert expect(call("GET", f"/api/tickets/{tid}", friend.token), 200)["ticket"]["status"] == "void"
    assert_ledger(org, {"gross_cents": 2783, "refunded_cents": 2633, "net_cents": 150, "fees_cents": 150, "tax_cents": 0})


@case("S4", "mixed order -> replay -> partial refund -> event cancellation")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    st = org.tt(ev["id"], "Seat", 7500, seats=["A1", "A2"], fee=300)
    ga = org.tt(ev["id"], "GA", 2000)
    org.promo(ev["id"], "SEATOFF", "amount", 1000, ticket_type_ids=[st["id"]])
    org.publish(ev["id"])
    u = User()
    items = [{"ticket_type_id": st["id"], "seats": ["A1", "A2"]}, {"ticket_type_id": ga["id"], "quantity": 1}]
    a = expect(order(u, ev["id"], items, "SEATOFF", key="s4"), 201)
    b = order(u, ev["id"], list(reversed(items)), "SEATOFF", key="s4")
    assert b.status == 201 and b.json["order"]["id"] == a["order"]["id"], b
    data = pay(u, a["order"]["id"])
    assert data["order"]["total_cents"] == 17628
    ga_ticket = next(t for t in data["tickets"] if t["seat"] is None)
    assert expect(org.refund(data["order"]["id"], [ga_ticket["id"]]), 201)["refund"]["amount_cents"] == 2260
    org.cancel_event(ev["id"])
    tickets = org.order_as_owner(data["order"]["id"])["tickets"]
    assert sorted(t.get("refunded_cents") for t in tickets) == [2260, 7684, 7684], tickets  # 6500+300+884
    assert_ledger(org, {"gross_cents": 17628, "refunded_cents": 17628, "net_cents": 0})


@case("S5", "teams: covered staff manage promos; lead sees only led-event ledger with fees/tax")
def _():
    org = Org()
    lead, member = User(), User()
    for u in (lead, member):
        expect(call("POST", org.p("/members"), org.owner.token, {"email": u.email, "role": "staff"}), 201)
    music = expect(call("POST", org.p("/teams"), org.owner.token, {"name": "Music"}), 201)["team"]
    sports = expect(call("POST", org.p("/teams"), org.owner.token, {"name": "Sports"}), 201)["team"]
    expect(call("POST", org.p(f"/teams/{music['id']}/members"), org.owner.token, {"user_id": lead.id, "role": "lead"}), 201)
    expect(call("POST", org.p(f"/teams/{music['id']}/members"), org.owner.token, {"user_id": member.id, "role": "member"}), 201)
    ev_m = org.event(tax_rate_bps=1000, team_id=music["id"])
    ev_s = org.event(tax_rate_bps=1000, team_id=sports["id"])
    tt_m = org.tt(ev_m["id"], "GA", 1000, fee=100)
    tt_s = org.tt(ev_s["id"], "GA", 1000, fee=100)
    org.publish(ev_m["id"])
    org.publish(ev_s["id"])
    org.promo(ev_m["id"], "MUSIC10", token=member.token)
    expect(call("GET", org.p(f"/events/{ev_s['id']}/promo-codes"), member.token), 404, "not_found")
    buy(User(), ev_m["id"], [{"ticket_type_id": tt_m["id"], "quantity": 1}], "MUSIC10")   # 900+100+100 = 1100
    buy(User(), ev_s["id"], [{"ticket_type_id": tt_s["id"], "quantity": 1}])              # 1000+100+110 = 1210
    lead_summary = expect(call("GET", org.p("/ledger"), lead.token), 200)["summary"]
    assert {k: lead_summary.get(k) for k in ("gross_cents", "fees_cents", "tax_cents")} == \
        {"gross_cents": 1100, "fees_cents": 100, "tax_cents": 100}, lead_summary
    assert_ledger(org, {"gross_cents": 2310, "fees_cents": 200, "tax_cents": 210})


# =========================================================================== A14.1 lifecycle (Q) cases

@case("Q01", "complete purchase: seats + percent promo + fee + tax -> pay -> me/orders, ticket view, ledger")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    st = org.tt(ev["id"], "Seat", 8000, seats=["A1", "A2", "A3"], fee=400)
    org.promo(ev["id"], "Q01PCT", "percent", 25)
    org.publish(ev["id"])
    u = User()
    data = buy(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["a2", "A1"]}], "q01pct")
    expected = {"subtotal_cents": 16000, "discount_cents": 4000, "fees_cents": 800, "tax_cents": 1664, "total_cents": 14464}
    assert money(data["order"]) == expected, data["order"]
    mine = expect(call("GET", "/api/me/orders", u.token), 200)["items"]
    assert len(mine) == 1 and money(mine[0]) == expected and mine[0]["status"] == "paid", mine
    listed = mine[0].get("tickets")
    assert listed and sorted(t["seat"] for t in listed) == ["A1", "A2"], f"me/orders must embed tickets: {mine[0]}"
    assert all(t.get("code") for t in listed), "buyer still holds both tickets, so codes are visible"
    one = expect(call("GET", f"/api/tickets/{listed[0]['id']}", u.token), 200)["ticket"]
    assert ticket_money([one]) == [(6000, 400, 832)] and one["transfer_count"] == 0, one
    assert seat_map(ev["id"], st["id"]) == {"A1": "sold", "A2": "sold", "A3": "available"}
    assert_ledger(org, {"gross_cents": 14464, "refunded_cents": 0, "net_cents": 14464, "fees_cents": 800, "tax_cents": 1664})


@case("Q02", "pricing immutability: price, fee, tax and promo changes after a pending order don't change it")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1000)
    tt = org.tt(ev["id"], price=3000, fee=200)
    p = org.promo(ev["id"], "Q02TEN", "percent", 10)
    org.publish(ev["id"])
    u = User()
    created = expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 2}], "Q02TEN"), 201)["order"]
    # per ticket: d=300 paid=2700 tax=(2900*10%)=290 -> 3190; x2 = 6380
    expected = {"subtotal_cents": 6000, "discount_cents": 600, "fees_cents": 400, "tax_cents": 580, "total_cents": 6380}
    assert money(created) == expected, created
    expect(call("PATCH", org.p(f"/events/{ev['id']}/ticket-types/{tt['id']}"), org.owner.token,
                {"price_cents": 9000, "fee_cents": 0}), 200)
    expect(call("PATCH", org.p(f"/events/{ev['id']}"), org.owner.token, {"tax_rate_bps": 2500}), 200)
    expect(call("PATCH", org.p(f"/events/{ev['id']}/promo-codes/{p['id']}"), org.owner.token, {"active": False}), 200)
    paid = pay(u, created["id"])
    assert money(paid["order"]) == expected and ticket_money(paid["tickets"]) == [(2700, 200, 290)] * 2, paid
    assert money(expect(call("GET", f"/api/orders/{created['id']}", u.token), 200)["order"]) == expected
    expect(order(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}], "Q02TEN"), 400, "invalid_promo_code")
    later = expect(order(User(), ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}]), 201)["order"]
    assert later["total_cents"] == 9000 + 2250, later
    assert_ledger(org, {"gross_cents": 6380})


@case("Q07", "mixed order is atomic: an unavailable seat holds nothing, unseated stock unchanged")
def _():
    org = Org()
    ev = org.event()
    st = org.tt(ev["id"], "Seat", 500, seats=["A1", "A2"])
    ga = org.tt(ev["id"], "GA", 100, quantity=5)
    org.publish(ev["id"])
    expect(order(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1"]}]), 201)
    expect(order(User(), ev["id"], [{"ticket_type_id": ga["id"], "quantity": 2},
                                    {"ticket_type_id": st["id"], "seats": ["A2", "A1"]}]), 409, "seat_unavailable")
    tts = {t["id"]: t for t in expect(call("GET", f"/api/events/{ev['id']}"), 200)["ticket_types"]}
    assert (tts[ga["id"]]["remaining"], tts[st["id"]]["remaining"]) == (5, 1), tts
    assert seat_map(ev["id"], st["id"]) == {"A1": "held", "A2": "available"}
    ok = expect(order(User(), ev["id"], [{"ticket_type_id": ga["id"], "quantity": 2},
                                         {"ticket_type_id": st["id"], "seats": ["a2"]}]), 201)["order"]
    assert ok["subtotal_cents"] == 700 and sum(i["quantity"] for i in ok["items"]) == 3, ok


@case("P01", "precedence 400 before 409: invalid promo on a sold-out type or taken seat is 400 invalid_promo_code")
def _():
    org = Org()
    ev = org.event()
    ga = org.tt(ev["id"], "GA", 100, quantity=1)
    st = org.tt(ev["id"], "Seat", 100, seats=["A1"])
    org.publish(ev["id"])
    buy(User(), ev["id"], [{"ticket_type_id": ga["id"], "quantity": 1}])
    expect(order(User(), ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1"]}]), 201)
    u = User()
    expect(order(u, ev["id"], [{"ticket_type_id": ga["id"], "quantity": 1}], "NOSUCHCODE"), 400, "invalid_promo_code",
           what="sold out + invalid code")
    expect(order(u, ev["id"], [{"ticket_type_id": st["id"], "seats": ["A1"]}], "NOSUCHCODE"), 400, "invalid_promo_code",
           what="seat taken + invalid code")


# =========================================================================== A14.1 concurrency (C) cases

@case("C01", "concurrency: 30 buyers race for 10 unseated units -> exactly 10 orders, rest 409 sold_out")
def _():
    org = Org()
    ev, tt = basic_event(org, price=500, quantity=10)
    users = [User() for _ in range(30)]
    res = concurrently([lambda u=u: order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}]) for u in users])
    no_5xx(res)
    assert sum(r.status == 201 for r in res) == 10, [r.status for r in res]
    assert all(r.code == "sold_out" for r in res if r.status != 201), res
    tt_now = expect(call("GET", f"/api/events/{ev['id']}"), 200)["ticket_types"][0]
    assert tt_now["remaining"] == 0, tt_now


@case("C02", "concurrency: 10 identical requests with one key -> one order, every response a 201 replay")
def _():
    org = Org()
    ev, tt = basic_event(org, quantity=50)
    org.promo(ev["id"], "C02KEY", max_redemptions=1)
    u = User()
    res = concurrently([lambda: order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 2}], "C02KEY", key="c02")
                        for _ in range(10)])
    no_5xx(res)
    assert all(r.status == 201 for r in res), [r for r in res if r.status != 201][:1]
    assert len({r.json["order"]["id"] for r in res}) == 1
    tt_now = expect(call("GET", f"/api/events/{ev['id']}"), 200)["ticket_types"][0]
    assert tt_now["remaining"] == 48 and len(expect(call("GET", "/api/me/orders", u.token), 200)["items"]) == 1


@case("C03", "concurrency: 6 simultaneous pays of one order -> one 200, others 409; one payment entry")
def _():
    org = Org()
    ev, tt = basic_event(org, price=1500, fee=100, tax=1300)
    u = User()
    created = expect(order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 2}]), 201)["order"]
    res = concurrently([lambda: call("POST", f"/api/orders/{created['id']}/pay", u.token, {"card_number": OK_CARD})
                        for _ in range(6)])
    no_5xx(res)
    assert sorted(r.status for r in res) == [200] + [409] * 5, [r.status for r in res]
    assert all(r.code == "invalid_order_state" for r in res if r.status == 409)
    payments = [e for e in org.ledger()["items"] if e["type"] == "payment"]
    assert [e["amount_cents"] for e in payments] == [2 * (1500 + 100 + 208)], payments  # 1600*13% = 208
    assert len(org.order_as_owner(created["id"])["tickets"]) == 2


@case("C04", "concurrency: overlapping promo purchases then overlapping refunds reconcile with the oracle")
def _():
    org = Org()
    ev = org.event(tax_rate_bps=1300)
    tt = org.tt(ev["id"], "GA", 2500, fee=350, quantity=100)
    org.promo(ev["id"], "C04OFF", "percent", 15, max_redemptions=6)
    org.publish(ev["id"])
    users = [User() for _ in range(12)]
    res = concurrently([lambda u=u: order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 2}], "C04OFF")
                        for u in users])
    no_5xx(res)
    won = [(u, r.json) for u, r in zip(users, res) if r.status == 201]
    assert len(won) == 6, [r.status for r in res]
    paid = concurrently([lambda u=u, d=d: call("POST", f"/api/orders/{d['order']['id']}/pay", u.token,
                                                {"card_number": OK_CARD}) for u, d in won])
    assert all(r.status == 200 for r in paid), paid
    refunds = concurrently([lambda r=r: org.refund(r.json["order"]["id"], [r.json["tickets"][0]["id"]]) for r in paid])
    assert all(r.status == 201 for r in refunds), refunds
    types = {"GA": {"price_cents": 2500, "fee_cents": 350}}
    model = []
    for _ in won:
        o = oracle.price_order([{"ticket_type": "GA", "quantity": 2}], types, 1300,
                               {"discount_type": "percent", "discount_value": 15})
        o.status = "paid"
        oracle.ordinary_refund(o, [0])
        model.append(o)
    assert all(r.json["refund"]["amount_cents"] == 2125 + 322 for r in refunds), refunds
    assert_ledger(org, oracle.ledger_summary(model))


@case("C05", "concurrency: released unit goes to the waitlist even while new buyers race for it")
def _():
    org = Org()
    ev, tt = basic_event(org, price=700, quantity=1)
    holder, waiter = User(), User()
    held = expect(order(holder, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}]), 201)["order"]
    expect(call("POST", f"/api/events/{ev['id']}/ticket-types/{tt['id']}/waitlist", waiter.token), 201)
    racers = [User() for _ in range(6)]
    res = concurrently([lambda: call("POST", f"/api/orders/{held['id']}/cancel", holder.token)]
                       + [lambda u=u: order(u, ev["id"], [{"ticket_type_id": tt["id"], "quantity": 1}]) for u in racers])
    no_5xx(res)
    expect(res[0], 200, what="cancel")
    assert all(r.status == 409 and r.code == "sold_out" for r in res[1:]), [r.status for r in res[1:]]
    pending = [o for o in expect(call("GET", "/api/me/orders", waiter.token), 200)["items"] if o["status"] == "pending"]
    assert len(pending) == 1 and pending[0]["total_cents"] == 700, pending


# --------------------------------------------------------------------------- runner

QUICK = {
    "B01-03", "B01-06", "B01-07", "B01-08", "B01-09", "B01-12",
    "B02-05", "B02-07", "B02-09", "B02-12", "B02-14", "B02-16",
    "B03-05", "B03-07", "B03-11", "B03-12", "B03-15",
    "B04-02", "B04-08", "B04-09", "B04-12", "B04-13", "B04-14",
    "Q01", "Q02", "Q07", "P01", "S3", "S4", "S5", "C01", "C03",
}

def main():
    global BASE
    ap = argparse.ArgumentParser(description="A14 independent Addendum B acceptance suite (see README.md)")
    ap.add_argument("--base", default=os.environ.get("A14_BASE", BASE), help="API base URL")
    ap.add_argument("--mode", choices=("quick", "full"), default="full", help="quick = release-gate subset")
    ap.add_argument("--only", action="append", default=[], help="id prefix, repeatable: B01, B03-1, Q, C")
    ap.add_argument("--case", action="append", default=[], help="exact case id, repeatable")
    ap.add_argument("--json", help="write machine-readable results to this path")
    ap.add_argument("--timeout", type=float, default=30.0, help="per-request timeout in seconds")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    BASE = args.base.rstrip("/")
    TIMEOUT[0] = args.timeout
    selected = [c for c in CASES
                if (args.mode == "full" or c[0] in QUICK)
                and ((not args.only and not args.case)
                     or any(c[0].startswith(p) for p in args.only) or c[0] in args.case)]
    if args.list:
        for cid, title, interp, _fn in selected:
            tag = ("Q " if cid in QUICK else "  ") + ("[interp] " if interp else "")
            print(f"{cid:8} {tag}{title}")
        print(f"{len(selected)} cases ({sum(c[0] in QUICK for c in selected)} in quick mode)")
        return 0
    try:
        health = call("GET", "/api/health", timeout=5)
    except (urllib.error.URLError, OSError) as exc:
        print(f"target unreachable at {BASE}: {exc}")
        return 2
    if health.status != 200:
        print(f"target not healthy at {BASE}: {health!r}")
        return 2
    counts = {"PASS": 0, "FAIL": 0, "INTERP": 0, "SKIP": 0}
    results = []
    started = time.time()
    for cid, title, interp, fn in selected:
        t0 = time.time()
        try:
            fn()
            kind, note = "PASS", ""
        except Skip as exc:
            kind, note = "SKIP", str(exc)
        except Exception as exc:  # noqa: BLE001 - one failing case must not stop the others
            kind = "INTERP" if interp else "FAIL"
            note = f"{type(exc).__name__}: {exc}"[:1500]
            if os.environ.get("A14_TRACE"):
                traceback.print_exc()
        took = time.time() - t0
        counts[kind] += 1
        results.append({"id": cid, "title": title, "result": kind, "seconds": round(took, 3),
                        "interpretation": interp, "quick": cid in QUICK, "detail": note})
        print(f"{kind:6} {cid:8} {took:6.2f}s  {title}" + (f"\n         {note}" if note else ""), flush=True)
    elapsed = time.time() - started
    print(f"\nrun {RUN} mode {args.mode} against {BASE}: " + ", ".join(f"{k} {v}" for k, v in counts.items())
          + f" of {len(selected)} in {elapsed:.1f}s")
    failed = [r["id"] for r in results if r["result"] == "FAIL"]
    if failed:
        print("FAILED: " + " ".join(failed))
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"run": RUN, "base": BASE, "mode": args.mode, "hold_seconds": HOLD,
                       "started": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)),
                       "seconds": round(elapsed, 1), "counts": counts, "results": results}, fh, indent=2)
        print(f"json written to {args.json}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
