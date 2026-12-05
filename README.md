# Gatehouse

Gatehouse is the backend API for a multi-tenant event ticketing system. A02 adds authentication, organizations, memberships and shared tenant authorization to the A01 runtime.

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

Run the suite against a disposable Gatehouse project. It uses PostgreSQL to verify sessions, tenant isolation, error precedence, pagination and concurrent writes. The suite also checks the A01 readiness, migration, event-lock and rollback behavior.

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

## Architecture

| Path | Responsibility |
| --- | --- |
| `gatehouse/main.py` | API assembly, lifespan and database-backed readiness |
| `gatehouse/api/` | Public error envelope, request parsing, keyset pagination and serialization |
| `gatehouse/db/` | Connection pool, transactions, SQL migration runner and outbox |
| `gatehouse/identity/` | Authentication, membership, tenant visibility and permission rules |
| `docker/` | Automatic random credentials and application database role |
| `tests/` | Contract and PostgreSQL integration tests |

Gatehouse is a modular monolith. The [engineering decisions](DECISIONS.md) describe shared authorization and PostgreSQL transaction conventions. The [requirements matrix](docs/REQUIREMENTS.md) connects A01 and A02 to implementation and checks. The [engineering log](docs/engineering-log.md) records observed acceptance results.
