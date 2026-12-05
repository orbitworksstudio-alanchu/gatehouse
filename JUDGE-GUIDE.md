# Judge guide — Gatehouse in three minutes

**What it is.** Gatehouse is a backend API for multi-tenant event ticketing. It covers organizations, nested teams, events, general-admission and reserved-seat inventory, orders with fees, tax and promo codes, mock payment, refunds, a ledger, waitlists, check-in, CSV import and export, ticket transfer and signed webhooks. It is written in Python 3.12 with FastAPI and PostgreSQL 16.

## Start and check readiness

Run `docker compose up` from the repository root. In another terminal, `curl -fsS http://localhost:8080/api/health` returns `{"status":"ok"}` once ready. Credentials and migrations are automatic. Reset a disposable instance with `docker compose down -v`.

## Run the tests

```sh
docker compose run --rm --build tests
```

The tests use a disposable PostgreSQL service. In the [independent suite](acceptance/README.md), Q01 checks a seated purchase with promo, fee and tax against the oracle. S3 transfers a discounted reserved ticket, checks the attendee report and refunds the original order. [Final acceptance results](docs/engineering-log.md#a16--final-release-verification)

## Where to look

| Question | Answer |
| --- | --- |
| How is it built? | [ARCHITECTURE.md](ARCHITECTURE.md): one diagram, module boundaries, data model |
| How are overselling and money errors prevented? | A shared event lock for inventory writes, database constraints and immutable price snapshots. [D03](DECISIONS.md#d03--locking-and-inventory-invariants) · [D21](DECISIONS.md#d21--addendum-b-pricing-and-refund-history) |
| Addendum A (teams) | `gatehouse/teams/`, [roles.md](roles.md), [D16](DECISIONS.md#d16--teams-and-hierarchical-authorization-a07-addendum-a), `tests/test_teams.py`, team-scoped cases in `tests/test_webhooks.py` |
| Addendum B (fees, promos, seats, transfers) | `gatehouse/orders/pricing.py`, `promos.py`, `promo_routes.py`, `tickets.py`, `gatehouse/events/seats.py`, migrations `0009`–`0012`, [D21–D24](DECISIONS.md#d21--addendum-b-pricing-and-refund-history), `tests/test_addendum_b.py` |
| Requirement → code → test trace | [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md) |
| Performance | [Reproduction](README.md#benchmark) · [Final measurements](docs/engineering-log.md#a16--final-release-verification) · [Method](DECISIONS.md#d19--full-scale-benchmark-method-a10) |
| Judgment calls | [DECISIONS.md](DECISIONS.md) |
| How agents built it | [HARNESS.md](HARNESS.md) |
| Known limitations | [README → Known limitations](README.md#known-limitations) |

## Tests by area

| Area | File |
| --- | --- |
| Foundation: validation, errors, migrations, pagination | `test_api.py`, `test_database.py`, `test_pagination.py` |
| Identity and tenancy | `test_identity.py` |
| Events, inventory, discovery | `test_events.py` |
| Orders, payment, idempotency, expiry, overselling races | `test_orders.py` |
| Refunds, ledger, waitlist, event cancellation | `test_finance.py` |
| Check-in, attendees, CSV, covers | `test_attendees.py` |
| Addendum A teams | `test_teams.py` |
| Webhooks (signing, retries, SSRF, team scope) | `test_webhooks.py` |
| Addendum B (pricing, promos, seats, transfers, races) | `test_addendum_b.py` |
| 50-client benchmark with invariant checks | `benchmark.py` |
