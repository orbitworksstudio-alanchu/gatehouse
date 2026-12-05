"""A10 full-scale benchmark: API-built fixture, seven scoring routes, persisted invariants.

Run against a disposable Compose project, never the normal installation:

    docker compose -p gatehouse-bench up -d --build --wait db api
    docker compose -p gatehouse-bench --profile test run --rm --build --no-deps \
        -e DB_HOST=db -e PYTHONPATH=. tests python tests/benchmark.py --base http://api:8080
    docker compose -p gatehouse-bench --profile test down -v

Every fixture row is created through public HTTP routes (registration, events, orders, payment,
refunds, CSV import, check-in and cancellation), so the inventory and ledger are produced by the
application itself. PostgreSQL is only read, for counts and invariants.
"""

import argparse
import asyncio
import json
import math
import platform
import random
import secrets
import time
from collections import Counter
from io import StringIO

import httpx

from gatehouse.config import Settings
from gatehouse.db.transactions import make_pool

SUCCESS = "4242424242424242"
EVENTS, CANCELLED, DRAFTS = 100, 5, 5          # 90 open, 5 cancelled after sales, 5 drafts
BUYERS, PAID_ORDERS = 250, 5_000
COMP_EVENTS, COMPS_PER_EVENT = 10, 500
REFUNDS, BUYER_CANCELS, PENDING, CHECK_INS = 150, 100, 100, 500


def h(token, key=False):
    out = {"Authorization": f"Bearer {token}"}
    if key:
        out["Idempotency-Key"] = secrets.token_urlsafe(18)
    return out


def ok(response, status):
    if response.status_code != status:
        raise RuntimeError(f"{response.request.method} {response.request.url.path}: "
                           f"{response.status_code} {response.text[:300]}")
    return response.json()


async def gather_limited(limit, coroutines):
    gate = asyncio.Semaphore(limit)

    async def run(coroutine):
        async with gate:
            return await coroutine
    return await asyncio.gather(*(run(c) for c in coroutines))


async def seed(client):
    rng = random.Random(10)
    started = time.perf_counter()
    owner = ok(await client.post("/api/auth/register", json={
        "email": f"owner-{secrets.token_hex(4)}@bench.test", "password": "benchmark-pass-1", "name": "Owner"}), 201)
    token = owner["token"]
    org = ok(await client.post("/api/orgs", headers=h(token), json={
        "name": "Benchmark Organization", "slug": f"bench-{secrets.token_hex(4)}"}), 201)["org"]
    base = f"/api/orgs/{org['id']}/events"

    async def buyer(index):
        return ok(await client.post("/api/auth/register", json={
            "email": f"buyer{index}-{secrets.token_hex(3)}@bench.test",
            "password": "benchmark-pass-1", "name": f"Buyer {index}"}), 201)["token"]
    buyers = await gather_limited(10, [buyer(i) for i in range(BUYERS)])

    async def event(index):
        e = ok(await client.post(base, headers=h(token), json={
            "title": f"Benchmark Event {index:03d}", "description": "A10 fixture", "timezone": "America/Toronto",
            "starts_at_local": f"2027-{index % 12 + 1:02d}-{index % 27 + 1:02d}T19:00",
            "ends_at_local": f"2027-{index % 12 + 1:02d}-{index % 27 + 1:02d}T23:00"}), 201)["event"]
        general = ok(await client.post(f"{base}/{e['id']}/ticket-types", headers=h(token), json={
            "name": "General", "price_cents": 2_500, "quantity": 800}), 201)["ticket_type"]
        vip = ok(await client.post(f"{base}/{e['id']}/ticket-types", headers=h(token), json={
            "name": "VIP", "price_cents": 9_000, "quantity": 100}), 201)["ticket_type"]
        if index < EVENTS - DRAFTS:
            ok(await client.post(f"{base}/{e['id']}/publish", headers=h(token)), 200)
        return {"id": e["id"], "general": general["id"], "vip": vip["id"]}
    events = await gather_limited(10, [event(i) for i in range(EVENTS)])
    published = events[:EVENTS - DRAFTS]
    to_cancel = published[-CANCELLED:]
    open_events = published[:-CANCELLED]

    async def purchase(index, pay=True):
        e = published[index % len(published)]
        buyer_token = buyers[index % BUYERS]
        items = [{"ticket_type_id": e["general"], "quantity": 2 if index % 5 == 0 else 1}]
        if index % 7 == 0:
            items.append({"ticket_type_id": e["vip"], "quantity": 1})
        order = ok(await client.post(f"/api/events/{e['id']}/orders", headers=h(buyer_token, key=True),
                                     json={"items": items}), 201)["order"]
        if pay:
            ok(await client.post(f"/api/orders/{order['id']}/pay", headers=h(buyer_token),
                                 json={"card_number": SUCCESS}), 200)
        return {"id": order["id"], "buyer": buyer_token, "event": e}
    paid = await gather_limited(32, [purchase(i) for i in range(PAID_ORDERS)])
    unpaid = await gather_limited(32, [purchase(PAID_ORDERS + i, pay=False) for i in range(PENDING + BUYER_CANCELS)])
    await gather_limited(32, [client.post(f"/api/orders/{o['id']}/cancel", headers=h(o["buyer"]))
                              for o in unpaid[:BUYER_CANCELS]])

    refundable = [o for o in paid if o["event"] in open_events]
    rng.shuffle(refundable)

    async def refund(order):
        detail = ok(await client.get(f"/api/orders/{order['id']}", headers=h(order["buyer"])), 200)
        tickets = [t["id"] for t in detail["tickets"]]
        chosen = tickets if len(tickets) == 1 else tickets[:1]   # full and partial refunds
        ok(await client.post(f"/api/orgs/{org['id']}/orders/{order['id']}/refunds", headers=h(token, key=True),
                             json={"ticket_ids": chosen}), 201)
    await gather_limited(16, [refund(o) for o in refundable[:REFUNDS]])

    async def comps(e, offset):
        out = StringIO()
        out.write("email,name,ticket_type\n")
        for i in range(COMPS_PER_EVENT):
            out.write(f"guest{offset + i}@bench.test,Guest {offset + i},General\n")
        ok(await client.post(f"{base}/{e['id']}/attendees/import", headers=h(token),
                             files={"file": ("guests.csv", out.getvalue().encode(), "text/csv")}), 200)
    await gather_limited(4, [comps(e, i * COMPS_PER_EVENT) for i, e in enumerate(open_events[:COMP_EVENTS])])

    async def check_in(order):
        detail = ok(await client.get(f"/api/orders/{order['id']}", headers=h(order["buyer"])), 200)
        code = detail["tickets"][0]["code"]
        ok(await client.post(f"{base}/{order['event']['id']}/check-in", headers=h(token), json={"code": code}), 200)
    unrefunded = [o for o in refundable[REFUNDS:]]
    await gather_limited(16, [check_in(o) for o in unrefunded[:CHECK_INS]])

    for e in to_cancel:
        ok(await client.post(f"{base}/{e['id']}/cancel", headers=h(token)), 200)
    return {
        "org": org["id"], "owner": token, "buyers": buyers, "open_events": open_events,
        "orders": [o for o in paid if o["event"] in open_events], "seed_seconds": time.perf_counter() - started,
    }


def percentile(values, fraction):
    """Nearest-rank percentile."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


async def measure(client, name, make_request, expected, *, clients, warmup, timed):
    async def drive(count, sink):
        remaining = iter(range(count))

        async def worker():
            for _ in remaining:
                method, url, kwargs = make_request()
                t0 = time.perf_counter()
                response = await client.request(method, url, **kwargs)
                await response.aread()
                sink.append(((time.perf_counter() - t0) * 1000, response.status_code))
        start = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(clients)))
        return time.perf_counter() - start

    await drive(warmup, [])
    samples = []
    wall = await drive(timed, samples)
    latencies = [ms for ms, _ in samples]
    statuses = Counter(status for _, status in samples)
    return {
        "route": name, "clients": clients, "timed_requests": len(samples),
        "p50_ms": round(percentile(latencies, 0.50), 2), "p95_ms": round(percentile(latencies, 0.95), 2),
        "p99_ms": round(percentile(latencies, 0.99), 2), "max_ms": round(max(latencies), 2),
        "throughput_rps": round(len(samples) / wall, 1),
        "unexpected": sum(n for status, n in statuses.items() if status != expected),
        "statuses": dict(statuses),
    }


async def benchmarks(client, fx, *, clients, warmup, timed):
    rng = random.Random(42)
    org, owner, events, orders = fx["org"], fx["owner"], fx["open_events"], fx["orders"]

    def any_event():
        return rng.choice(events)

    def create_order():
        e, buyer = any_event(), rng.choice(fx["buyers"])
        return "POST", f"/api/events/{e['id']}/orders", {
            "headers": h(buyer, key=True), "json": {"items": [{"ticket_type_id": e["general"], "quantity": 1}]}}

    def order_detail():
        o = rng.choice(orders)
        return "GET", f"/api/orders/{o['id']}", {"headers": h(o["buyer"])}

    routes = [
        ("public_event_list", lambda: ("GET", "/api/events", {}), 200),
        ("public_event_detail", lambda: ("GET", f"/api/events/{any_event()['id']}", {}), 200),
        ("order_detail", order_detail, 200),
        ("org_order_list", lambda: ("GET", f"/api/orgs/{org}/orders", {"headers": h(owner)}), 200),
        ("attendee_list", lambda: ("GET", f"/api/orgs/{org}/events/{any_event()['id']}/attendees",
                                   {"headers": h(owner)}), 200),
        ("ledger", lambda: ("GET", f"/api/orgs/{org}/ledger", {"headers": h(owner)}), 200),
        ("order_creation", create_order, 201),
    ]
    results = []
    for name, make_request, expected in routes:
        results.append(await measure(client, name, make_request, expected,
                                     clients=clients, warmup=warmup, timed=timed))
        print(json.dumps(results[-1]), flush=True)
    return results


INVARIANTS = {
    "inventory_counter_mismatch": """
        WITH pending AS (
            SELECT i.ticket_type_id AS id, sum(i.quantity) AS held FROM order_items i
            JOIN orders o ON o.id = i.order_id WHERE o.status = 'pending' GROUP BY 1
        ), issued AS (SELECT ticket_type_id AS id, count(*) AS sold FROM tickets WHERE status <> 'void' GROUP BY 1)
        SELECT count(*) FROM ticket_types t LEFT JOIN pending USING (id) LEFT JOIN issued USING (id)
        WHERE t.held <> coalesce(pending.held, 0) OR t.sold <> coalesce(issued.sold, 0)
           OR t.held < 0 OR t.sold < 0 OR t.held + t.sold > t.quantity""",
    "paid_order_payment_mismatch": """
        SELECT count(*) FROM orders o LEFT JOIN ledger_entries l ON l.order_id = o.id AND l.type = 'payment'
        WHERE (o.status IN ('paid', 'partially_refunded', 'refunded') AND o.total_cents > 0
               AND l.amount_cents IS DISTINCT FROM o.total_cents)
           OR (o.status IN ('pending', 'cancelled', 'expired') AND l.id IS NOT NULL)""",
    "refund_ledger_mismatch": """
        SELECT count(*) FROM refunds r LEFT JOIN ledger_entries l ON l.refund_id = r.id
        LEFT JOIN (
            SELECT rt.refund_id, sum(t.refunded_cents) AS s
            FROM refund_tickets rt JOIN tickets t ON t.id = rt.ticket_id GROUP BY 1
        ) rt ON rt.refund_id = r.id
        WHERE coalesce(rt.s, 0) <> r.amount_cents
           OR (r.amount_cents > 0 AND l.amount_cents IS DISTINCT FROM r.amount_cents)""",
    "over_refunded_orders": """
        SELECT count(*) FROM orders o JOIN (SELECT order_id, sum(amount_cents) AS s FROM ledger_entries
        WHERE type = 'refund' GROUP BY 1) r ON r.order_id = o.id WHERE r.s > o.total_cents""",
    "refunded_ticket_not_void": """
        SELECT count(*) FROM refund_tickets rt JOIN tickets t ON t.id = rt.ticket_id WHERE t.status <> 'void'""",
    "order_status_ticket_mismatch": """
        SELECT count(*) FROM orders o WHERE
           (o.status = 'refunded' AND EXISTS (SELECT 1 FROM tickets t WHERE t.order_id = o.id AND t.status <> 'void'))
        OR (o.status = 'paid' AND EXISTS (SELECT 1 FROM tickets t WHERE t.order_id = o.id AND t.status = 'void'))
        OR (o.status IN ('pending', 'cancelled', 'expired')
            AND EXISTS (SELECT 1 FROM tickets t WHERE t.order_id = o.id AND t.status <> 'void'))""",
    "cancelled_event_live_rows": """
        SELECT (SELECT count(*) FROM tickets t JOIN events e ON e.id = t.event_id
                WHERE e.status = 'cancelled' AND t.status <> 'void')
             + (SELECT count(*) FROM orders o JOIN events e ON e.id = o.event_id
                WHERE e.status = 'cancelled' AND o.status IN ('pending', 'paid', 'partially_refunded'))""",
    "order_pricing_mismatch": """
        WITH priced AS (
            SELECT order_id, sum(quantity * unit_price_cents) AS subtotal,
                   sum(quantity * (unit_price_cents - price_paid_cents)) AS discount,
                   sum(quantity * fee_cents) AS fees, sum(quantity * tax_cents) AS tax
            FROM order_items GROUP BY order_id
        )
        SELECT count(*) FROM orders o LEFT JOIN priced p ON p.order_id = o.id
        WHERE (o.subtotal_cents, o.discount_cents, o.fees_cents, o.tax_cents)
          IS DISTINCT FROM (p.subtotal, p.discount, p.fees, p.tax)""",
    "seat_counter_mismatch": """
        WITH status_counts AS (
            SELECT ticket_type_id, count(*) AS quantity,
                   count(*) FILTER (WHERE status = 'held') AS held,
                   count(*) FILTER (WHERE status = 'sold') AS sold
            FROM seats GROUP BY ticket_type_id
        )
        SELECT count(*) FROM ticket_types t LEFT JOIN status_counts s ON t.id = s.ticket_type_id
        WHERE (t.seated AND (t.quantity, t.held, t.sold) IS DISTINCT FROM (s.quantity, s.held, s.sold))
           OR (NOT t.seated AND s.ticket_type_id IS NOT NULL)""",
    "duplicate_ticket_codes": "SELECT count(*) - count(DISTINCT code) FROM tickets",
}


async def verify(pool, client, fx):
    out = {}
    async with pool.connection() as connection:
        for name, statement in INVARIANTS.items():
            out[name] = int((await (await connection.execute(statement)).fetchone())[0])
        counts = {}
        for table in ("organizations", "users", "events", "ticket_types", "orders", "tickets",
                      "ledger_entries", "refunds"):
            counts[table] = (await (await connection.execute(f"SELECT count(*) FROM {table}")).fetchone())[0]
        for column, table in (("status", "events"), ("status", "orders"), ("status", "tickets"), ("type", "ledger_entries")):
            rows = await (await connection.execute(f"SELECT {column}, count(*) FROM {table} GROUP BY 1 ORDER BY 1")).fetchall()
            counts[f"{table}_by_{column}"] = dict(rows)
        comp = await (await connection.execute("SELECT count(*) FROM tickets WHERE order_id IS NULL")).fetchone()
        counts["complimentary_tickets"] = comp[0]
        (gross,) = await (await connection.execute("""
            SELECT coalesce(sum(total_cents), 0) FROM orders
            WHERE organization_id = %s AND status IN ('paid', 'partially_refunded', 'refunded')
        """, (fx["org"],))).fetchone()
        refunded, fees, tax = await (await connection.execute("""
            SELECT coalesce(sum(t.refunded_cents) FILTER (WHERE t.status = 'void'), 0),
                   coalesce(sum(t.fee_cents) FILTER (
                       WHERE t.refunded_cents <= t.price_paid_cents + t.tax_cents), 0),
                   coalesce(sum(t.tax_cents) FILTER (WHERE t.status <> 'void'), 0)
            FROM tickets t JOIN orders o ON o.id = t.order_id WHERE o.organization_id = %s
        """, (fx["org"],))).fetchone()
        analyzed = await (await connection.execute("""
            SELECT relname, last_autoanalyze IS NOT NULL OR last_analyze IS NOT NULL FROM pg_stat_user_tables
            WHERE relname IN ('orders', 'tickets', 'ledger_entries', 'events') ORDER BY 1""")).fetchall()
    summary = ok(await client.get(f"/api/orgs/{fx['org']}/ledger", headers=h(fx["owner"])), 200)["summary"]
    out["ledger_summary_api"] = summary
    gross, refunded = int(gross), int(refunded)
    out["ledger_summary_sql"] = {
        "gross_cents": gross, "refunded_cents": refunded, "net_cents": gross - refunded,
        "fees_cents": int(fees), "tax_cents": int(tax),
    }
    out["ledger_summary_matches"] = summary == out["ledger_summary_sql"]
    out["tables_analyzed"] = dict(analyzed)
    return counts, out


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://api:8080")
    parser.add_argument("--clients", type=int, default=50)
    parser.add_argument("--warmup", type=int, default=250)
    parser.add_argument("--timed", type=int, default=2_000)
    args = parser.parse_args()
    limits = httpx.Limits(max_connections=args.clients, max_keepalive_connections=args.clients)
    async with httpx.AsyncClient(base_url=args.base, timeout=30, limits=limits) as client, \
            make_pool(Settings.from_env(), name="benchmark", max_size=2) as pool:
        ok(await client.get("/api/health"), 200)
        fx = await seed(client)
        print(json.dumps({"seed_seconds": round(fx["seed_seconds"], 1)}), flush=True)
        counts_before, _ = await verify(pool, client, fx)
        print(json.dumps({"fixture_counts": counts_before}), flush=True)
        results = await benchmarks(client, fx, clients=args.clients, warmup=args.warmup, timed=args.timed)
        counts_after, invariants = await verify(pool, client, fx)
    report = {"platform": platform.machine(), "python": platform.python_version(), "args": vars(args),
              "fixture_counts": counts_before, "post_run_counts": counts_after,
              "results": results, "invariants": invariants}
    print("REPORT " + json.dumps(report, default=int), flush=True)
    failed = [name for name in INVARIANTS if invariants[name]] + [r["route"] for r in results if r["unexpected"]]
    if failed or not invariants["ledger_summary_matches"]:
        raise SystemExit(f"Benchmark checks failed: {failed or ['ledger_summary']}")


if __name__ == "__main__":
    asyncio.run(main())
