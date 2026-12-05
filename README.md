# Gatehouse

Gatehouse is the backend API for a multi-tenant event ticketing system. It supports authentication, organizations, memberships, event management, public discovery and ticket-type inventory.

## Run

From the repository root, with Docker Engine and Compose available:

```sh
docker compose up
```

From another terminal:

```sh
curl --fail --silent --show-error http://localhost:8080/api/health
```

The ready response is HTTP 200 with `{"status":"ok"}`. First startup builds pinned images, generates credentials, initializes PostgreSQL and applies the SQL migrations automatically. Only the API publishes a port, bound to IPv4 loopback. `docker compose restart` keeps the database and cursor key. For a disposable installation, `docker compose down -v` discards both named volumes and the next startup initializes fresh state.

## Test

With this project's Compose services running:

```sh
docker compose run --rm --build tests
```

Run the suite against a disposable Gatehouse project. It uses PostgreSQL to verify sessions, tenant isolation, error precedence, pagination and concurrent writes. The suite also checks event publication, DST conversion, inventory constraints, readiness, migrations and transaction rollback.

## Identity API

Send JSON to routes with a body. Protected routes take an `Authorization: Bearer <token>` header. The registration or login response provides the token. User objects contain `id`, `email`, `name` and `created_at`. An organization contains `id`, `name`, `slug` and `created_at`.

| Method and path | Access | Body | Success |
| --- | --- | --- | --- |
| `POST /api/auth/register` | Public | `email`, `password`, `name` | 201 `{user, token}` |
| `POST /api/auth/login` | Public | `email`, `password` | 200 `{user, token}` |
| `POST /api/auth/logout` | Signed in | Empty | 204 |
| `GET /api/me` | Signed in | — | 200 `{user}` |
| `POST /api/orgs` | Signed in | `name`, `slug` | 201 `{org}` |
| `GET /api/orgs` | Signed in | — | 200 `{items, next_cursor}`, each item is an organization with the caller's `role` |
| `GET /api/orgs/{orgId}` | Member | — | 200 `{org}` |
| `GET /api/orgs/{orgId}/members` | Member | — | 200 `{items, next_cursor}`, each item contains `user` and `role` |
| `POST /api/orgs/{orgId}/members` | Owner | `email`, `role` | 201 `{user, role}` |
| `PATCH /api/orgs/{orgId}/members/{userId}` | Owner | `role` | 200 `{user, role}` |
| `DELETE /api/orgs/{orgId}/members/{userId}` | Owner | Empty | 204 |

Registration accepts passwords of 10 to 1,024 characters. Emails are case-insensitive and stored lowercase. Slugs are 3 to 40 lowercase letters, digits or hyphens. The creator becomes an owner. Owners can add an existing user as an `owner` or `staff`, subject to the organization's last-owner rule.

Lists default to 50 items, cap `limit` at 100 and return the oldest records first. Pass the opaque `next_cursor` as `cursor` on the same list with the same caller. A null cursor marks the final page. Organization lists order by organization creation and member lists by membership creation.

Tokens expire after 24 hours. Logout revokes the token used for that request. The eleventh failed login for an email in a rolling 60-second window returns `429 rate_limited`. Even a correct password receives 429 while more than ten failures remain in that window. Error bodies use `{"error":{"code":"…","message":"…"}}`.

## Events and ticket types

In the table, `E` stands for `/api/orgs/{orgId}/events`.

| Method and path | Access | Body | Success |
| --- | --- | --- | --- |
| `POST E` | Owner or staff | `title`, `description`, `timezone`, `starts_at_local`, `ends_at_local` | 201 `{event}` |
| `GET E` | Member | — | 200 `{items, next_cursor}` |
| `GET E/{eventId}` | Member | — | 200 `{event, ticket_types}` |
| `PATCH E/{eventId}` | Owner or staff | Any subset of event creation fields | 200 `{event}` |
| `POST E/{eventId}/publish` | Owner or staff | Empty body or empty JSON object | 200 `{event}` |
| `POST E/{eventId}/ticket-types` | Owner or staff | `name`, `price_cents`, `quantity`, optional `max_per_order`, `sales_start`, `sales_end` | 201 `{ticket_type}` |
| `PATCH E/{eventId}/ticket-types/{ttId}` | Owner or staff | Any subset of ticket-type creation fields | 200 `{ticket_type}` |
| `GET /api/events` | Public | — | 200 `{items, next_cursor}` |
| `GET /api/events/{eventId}` | Public | — | 200 `{event, ticket_types}` |

New events are drafts. Publishing requires a ticket type and is idempotent. Organization members can read all statuses. Public discovery shows published events only and accepts an optional `org` slug on the list. An unknown slug produces an empty list. Private and public lists page oldest first, and cursors are bound to their endpoint and applicable tenant, caller and filter. Event and ticket-type responses use opaque IDs in `org` and `event` references.

Supply an IANA time zone and local timestamps without offsets. The API rejects nonexistent local times and resolves ambiguous times to the earlier UTC instant. A timezone-only edit preserves both local clock values and recalculates their UTC instants. The UTC end must follow the start. UTC responses end in `Z`.

A ticket type accepts integer cents from 0 to 100,000,000, quantity from 1 to 1,000,000 and a per-order maximum from 1 to 1,000 (default 10). The sales window opens at `sales_start` when supplied, and closes at the earlier of `sales_end` and event start. Omit either bound or use JSON null to clear it. `remaining` subtracts both held and sold inventory from quantity. A quantity reduction below held plus sold returns `409 quantity_below_sold`.

## Architecture

| Path | Responsibility |
| --- | --- |
| `gatehouse/main.py` | API assembly, lifespan and database-backed readiness |
| `gatehouse/api/` | Public error envelope, request parsing, keyset pagination and serialization |
| `gatehouse/db/` | Connection pool, transactions, SQL migration runner and outbox |
| `gatehouse/events/` | Event lifecycle, discovery, timezone conversion and ticket inventory |
| `gatehouse/identity/` | Authentication, membership, tenant visibility and permission rules |
| `docker/` | Automatic random credentials and application database role |
| `tests/` | Contract and PostgreSQL integration tests |

Gatehouse is a modular monolith. The [engineering decisions](DECISIONS.md) describe shared authorization and PostgreSQL transaction conventions. The [requirements matrix](docs/REQUIREMENTS.md) connects A01 through A03 to implementation and checks. The [engineering log](docs/engineering-log.md) records observed acceptance results.
